"""Immutable snapshots for selected composer files and published robot attachments."""

import asyncio
import hashlib
import mimetypes
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import pdf_preview

# DingTalk's single-request robot media upload limit.
MAX_BYTES = 20 * 1024 * 1024
_AUDIO = {".aac", ".amr", ".caf", ".flac", ".m4a", ".mp3", ".oga", ".ogg", ".opus", ".wav"}
_VIDEO = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"}


class AttachmentTooLarge(ValueError):
    pass


def name_of(value):
    name = str(value or "").replace("\\", "/").split("/")[-1]
    # These names also enter Hermes reference syntax and multipart headers.
    name = re.sub(r'[\x00-\x1f\x7f@"\x27`<>:|?*]', "_", name).strip(" .")
    if len(name.encode()) > 200:
        stem, ext = os.path.splitext(name)
        ext = ext.encode()[:32].decode(errors="ignore")
        name = stem.encode()[:200 - len(ext.encode())].decode(errors="ignore") + ext
    return name or "attachment"


def kind_of(name):
    ext = Path(name).suffix.lower()
    if ext in _AUDIO:
        return "audio"
    if ext in _VIDEO:
        return "video"
    return "file"


def snapshot(home, binding, raw):
    from agent.context_references import _ensure_own_profile_path, _ensure_reference_path_allowed
    from agent.file_safety import deny_path_under
    from agent.history_commentary import _owning_home
    from gateway.platforms.base import validate_media_delivery_path
    from gateway.session_ingress_media import _open_regular

    with _owning_home(home):
        safe = validate_media_delivery_path(str(raw), session_key=binding.get("session_key", ""))
        if not safe:
            raise ValueError("file outside media delivery policy")
        path = Path(safe)
        _ensure_own_profile_path(path, home)
        _ensure_reference_path_allowed(path)
        if any(deny_path_under(path, home / folder) for folder in ("plugin-data", "backups", "logs")):
            raise ValueError("private profile data")
        with _open_regular(path) as handle:
            size = os.fstat(handle.fileno()).st_size
            if size > MAX_BYTES:
                raise ValueError("file exceeds 20 MiB")
            data = handle.read(size + 1)
        if len(data) != size:
            raise ValueError("file changed during capture")
    return data


def remember_pick(mirror, sid, result):
    if not result.get("attached") or not result.get("ref_text") or not result.get("path"):
        return
    name = name_of(result.get("name") or result["path"])
    # Stage an exact selection, not arbitrary prose later containing a matching path.
    try:
        data = snapshot(mirror.home, mirror.binding, result["path"])
        error = None
    except (OSError, ValueError) as exc:
        data, error = None, type(exc).__name__
    with mirror.db() as con:
        now = time.time()
        con.execute("INSERT OR REPLACE INTO selected_files(session,ref,name,data,error,selected_at) VALUES (?,?,?,?,?,?)",
                    (sid, result["ref_text"], name, data, error, now))


def take_picks(con, sid, text):
    # The native composer puts its file chips on standalone lines before a blank line and caption.
    # Compare exactly with file.attach's result for this paired session; never open a path from text.
    first, separator, rest = text.partition("\n\n")
    retained, matches = [], []
    in_chips = True
    for line in first.splitlines():
        row = None
        if not line.startswith(("@file:", "@image:")):
            in_chips = False
        if in_chips and line.startswith("@file:"):
            row = con.execute("SELECT name,data,error FROM selected_files WHERE session=? AND ref=? AND selected_at>=?",
                              (sid, line, time.time() - 7 * 86400)).fetchone()
        if row is None:
            retained.append(line)
        else:
            matches.append(row)
            con.execute("DELETE FROM selected_files WHERE session=? AND ref=?", (sid, line))
    if not matches:
        return text, []
    return "\n\n".join(filter(None, ("\n".join(retained), rest if separator else ""))), matches


def enqueue(con, key, role, kind, name, data):
    entry = con.execute("INSERT OR IGNORE INTO outgoing(local_key,kind,body) VALUES (?,?, '')", (key, role))
    if entry.rowcount:
        con.execute("INSERT INTO file_outbox(seq,kind,name,data) VALUES (?,?,?,?)",
                    (entry.lastrowid, kind, name, data))


def send_user(dws, root, args, part):
    kind, name, data = part
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp) / name_of(name)
        path.write_bytes(data)
        return dws([*args, "--msg-type", kind, "--file", "./" + path.name, "--yes"], cwd=tmp)


def incoming(raw):
    kind = getattr(raw, "message_type", None)
    ext = (getattr(raw, "extensions", None) or {}).get("content") or {}
    if not isinstance(ext, dict):
        ext = {}
    aliases = {"voice": "audio", "picture": "image", "document": "file"}
    defaults = {"audio": "voice.amr", "video": "video.mp4", "file": "attachment", "image": "image"}
    if kind == "richText":
        rich = getattr(raw, "rich_text_content", None) or getattr(raw, "rich_text", None)
        members = getattr(rich, "rich_text_list", rich)
        if not isinstance(members, list):
            return None
    elif kind in ("audio", "voice", "video", "file"):
        members = [dict(ext, type=kind)]
    else:
        return None
    parts, counts = [], {}
    for item in members:
        if not isinstance(item, dict):
            return None
        kind = item.get("type") or ("image" if item.get("pictureDownloadCode") else "text")
        if kind in ("text", "at"):
            continue
        kind = aliases.get(kind, kind)
        if kind not in defaults:
            return None
        name = name_of(item.get("fileName") or item.get("name") or defaults[kind])
        parts.append({"kind": kind, "name": name, "index": counts.get(kind, 0),
                      "code": item.get("downloadCode") or item.get("download_code") or item.get("pictureDownloadCode") or ""})
        size = item.get("fileSize") or item.get("size")
        if isinstance(size, int):
            parts[-1]["size"] = size
        counts[kind] = counts.get(kind, 0) + 1
    return parts or None


def incoming_name(path, name, kind):
    """DingTalk voice callbacks can omit the filename even for AAC or MP3 bytes."""
    name = name_of(name)
    if kind == "file" and not Path(name).suffix and pdf_preview.has_pdf_header(path):
        return name_of(name + ".pdf")
    if kind not in ("audio", "video"):
        return name
    with path.open("rb") as handle:
        head = handle.read(32)
    suffix = None
    if head.startswith(b"#!AMR"):
        suffix = ".amr"
    elif head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 255 and head[1] & 0xe6 == 0xe2):
        suffix = ".mp3"
    elif len(head) >= 2 and head[0] == 255 and head[1] & 0xf6 == 0xf0:
        suffix = ".aac"
    elif head.startswith(b"OggS"):
        suffix = ".ogg"
    elif head[4:8] == b"ftyp":
        suffix = ".m4a" if kind == "audio" else ".mp4"
    elif head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        suffix = ".wav"
    if suffix and Path(name).suffix.lower() != suffix:
        return name_of(Path(name).stem + suffix)
    return name


def stage_incoming(mirror, mid, sources, download):
    """DingTalk downloads are owned by one DM. Publish stable, private, openable Hermes file refs."""
    base = mirror.home / "attachments" / "dingtalk-bridge" / hashlib.sha256(mid.encode()).hexdigest()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = []
    for i, source in enumerate(sources):
        if source.get("size", 0) > MAX_BYTES:
            raise AttachmentTooLarge
        directory = base / str(i)
        directory.mkdir(mode=0o700, exist_ok=True)
        existing = [p for p in directory.iterdir() if p.is_file() and not p.is_symlink() and not p.name.startswith(".")]
        if existing:
            path = existing[0]
        else:
            with tempfile.TemporaryDirectory(dir=base) as tmp:
                fetched, name = download(mid, source, Path(tmp), i)
                if not fetched.is_file() or fetched.is_symlink():
                    raise ValueError("invalid incoming file")
                if fetched.stat().st_size > MAX_BYTES:
                    raise AttachmentTooLarge
                path = directory / incoming_name(fetched, name, source["kind"])
                fetched.chmod(0o600)
                os.replace(fetched, path)
        preview = playable_voice(path)
        part = {"kind": source["kind"], "path": str(preview),
                "mime": mimetypes.guess_type(preview.name)[0] or "application/octet-stream"}
        if source.get("implicit_caption"):
            part["implicit_caption"] = source["implicit_caption"]
        if path != preview:
            part["original_path"] = str(path)
        if source["kind"] == "file" and (cover := pdf_preview.first_page(path)):
            part["cover"] = str(cover)
        staged.append(part)
    return staged


def playable_voice(path):
    """Keep the original voice note; give clients with no AMR/CAF decoder an MP3 player."""
    suffix = path.suffix.lower()
    if suffix not in (".amr", ".caf"):
        return path
    from speech.transcription.audio import _find_ffmpeg_binary
    ffmpeg = _find_ffmpeg_binary()
    if not ffmpeg:
        return path
    previews = path.parent / ".preview"
    previews.mkdir(mode=0o700, exist_ok=True)
    target = previews / (path.stem + ".mp3")
    if target.is_file():
        return target
    try:
        with tempfile.TemporaryDirectory(dir=previews) as tmp:
            out = Path(tmp) / "voice.mp3"
            args = [ffmpeg, "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
                    "-f", suffix[1:], "-i", str(path), "-map", "0:a:0", "-vn", "-ac", "1",
                    "-b:a", "64k", "-fs", str(MAX_BYTES + 1), str(out)]
            subprocess.run(args, check=True, capture_output=True, timeout=90)
            if 0 < out.stat().st_size < MAX_BYTES:
                out.chmod(0o600)
                os.replace(out, target)
                return target
    except (OSError, subprocess.SubprocessError):
        pass
    return path


def download_member(mirror, mid, source, directory, index, resolve_code):
    """Use typed resources from exactly this DM and message, or the robot's authenticated callback."""
    target = directory / "download.bin"
    name = source["name"]
    try:
        detail = mirror.dws(["chat", "message", "list-by-ids", "--msg-ids", mid])
        matches = [m for m in (detail.get("result") or {}).get("messages", [])
                   if (m.get("openMessageId") or m.get("messageId")) == mid
                   and m.get("openConversationId") == mirror.binding["chat_id"]]
        if len(matches) != 1:
            raise ValueError("no matching attachment message")
        msg = matches[0]
        refs = [r for r in msg.get("resourceRefs") or [] if isinstance(r, dict)
                and r.get("resourceIdType") in ("mediaId", "fileId") and r.get("resourceId")
                and r.get("contentType") not in ("image", "thumbnail", "cover")]
        typed = [r for r in refs if r.get("contentType") == source["kind"]
                 or (source["kind"] == "audio" and r.get("contentType") == "voice")]
        if typed:
            ref = typed[source.get("index", index)]
        elif len(refs) == 1 and msg.get("messageType") != "richText":
            ref = refs[0]
        else:
            raise ValueError("no unambiguous attachment resource")
        name = ref.get("fileName") or ref.get("name") or name
        args = ["chat", "+messages-resource-download", "--message-id", mid, "--open-conversation-id",
                mirror.binding["chat_id"], "--type", ref["resourceIdType"], "--resource-id", ref["resourceId"],
                "--output", "./" + target.name]
        mirror.dws(args, cwd=directory)
        return target, name
    except (OSError, ValueError, RuntimeError, IndexError, KeyError):
        if not source.get("code"):
            raise
    from urllib.parse import urlsplit
    from gateway.platforms.base import _cache_media_from_url
    code = source["code"]
    if urlsplit(code).scheme:
        url = urlsplit(code)
        if url.scheme != "https" or not (url.hostname or "").endswith((".dingtalk.com",".alicdn.com",".aliyuncs.com")):
            raise ValueError("unexpected media host")
        locator = code
    else:
        locator = resolve_code(code)
    def store(data, ext):
        if len(data) > MAX_BYTES:
            raise AttachmentTooLarge
        target.write_bytes(data)
        return str(target)
    asyncio.run(_cache_media_from_url(locator, ".bin", 0, media_type="document", accept="*/*",
                                      cache_fn=store, log_label="DingTalk attachment"))
    return target, name


def prompt_fields(text, parts):
    from agent.context_references import format_reference_value
    from . import images
    photos = [{"path": part["path"], "mime": part["mime"]} for part in parts if part["kind"] == "image"]
    fields = images.prompt_fields("", photos) if photos else {}
    photo_refs = iter(fields.get("text", "").strip().splitlines())
    refs = []
    for part in parts:
        if part["kind"] == "image":
            refs.append(next(photo_refs))
        else:
            refs.append("@file:" + format_reference_value(part["path"]))
            if part.get("cover"):
                # The file picker renders a .jpg file ref inline, in both a started
                # receipt and history. The cover needs no separate vision slot.
                refs.append("@file:" + format_reference_value(part["cover"]))
    # Hermes lifts only the leading file block into the composer's attachment row.
    fields["text"] = "\n\n".join(filter(None, ("\n".join(refs), text.rstrip())))
    return fields

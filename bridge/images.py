"""Image transport for paired user messages. Media always originates in structured attachments."""

import asyncio
import hashlib
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
# DWS accepts up to nine inline images per personal Markdown message.
DWS_IMAGE_BATCH = 9
DWS_IMAGE_BYTES = 10 * 1024 * 1024


def read_outgoing(home, attachment):
    from agent.history_commentary import _owning_home
    from gateway.session_ingress_media import restore_native_media, sniff_image_mime

    refs, mimes = attachment["media"], attachment["media_types"]
    if not refs or len(refs) != len(mimes) or any(m not in EXTENSIONS for m in mimes):
        raise ValueError("unsupported image batch")
    if any(not 0 < ref["size"] <= DWS_IMAGE_BYTES for ref in refs):
        raise ValueError("outside DWS image size limit")
    with _owning_home(home):
        paths = restore_native_media(refs)
    images = []
    for path, ref, mime in zip(paths, refs, mimes):
        data = Path(path).read_bytes()
        if hashlib.sha256(data).hexdigest() != ref["sha256"] or sniff_image_mime(data) != mime:
            raise ValueError("image differs from the admitted bytes")
        images.append((mime, data))
    return images


def send_outgoing(dws, root, args, caption, images):
    # Only bridge-generated filenames enter Markdown's image grammar. The caption is literal
    # human text, including when it itself contains a Markdown image or a local filepath.
    plain = re.sub(r"([\\\x60*{}\[\]()<>#+.!_|~\-])", r"\\\1", caption)
    with tempfile.TemporaryDirectory(prefix="upload-", dir=root) as temp:
        lines = []
        for i, (mime, data) in enumerate(images):
            name = f"image-{i + 1}{EXTENSIONS[mime]}"
            (Path(temp) / name).write_bytes(data)
            lines.append(f"![图片](./{name})")
        if plain:
            lines.append(plain)
        return dws([*args, "--markdown", "-", "--body-stdin", "--yes"], "\n\n".join(lines), cwd=temp)


def incoming_sources(event):
    """None for unrelated media, [] for text. A missing image locator stays an image receipt."""
    raw = event.raw_message
    wire_type = getattr(raw, "message_type", None)
    kind = getattr(event, "message_type", None)
    event_type = getattr(kind, "value", kind)
    urls = list(getattr(event, "media_urls", None) or [])
    types = list(getattr(event, "media_types", None) or [])
    if event_type not in ("text", "photo") or wire_type not in ("text", "picture", "image", "file", "richText"):
        return None
    rich = getattr(raw, "rich_text_content", None) or getattr(raw, "rich_text", None)
    items = getattr(rich, "rich_text_list", rich) or []
    if wire_type == "richText" and isinstance(items, list):
        pictures = []
        for item in items:
            if not isinstance(item, dict):
                return None
            kind = item.get("type")
            if kind in ("picture", "image") or item.get("pictureDownloadCode"):
                pictures.append(item.get("downloadCode") or item.get("pictureDownloadCode") or item.get("download_code"))
            elif kind not in (None, "", "text", "at"):
                return None
        if pictures:
            if all(pictures):
                return pictures
            if len(urls) != len(pictures):
                return [""]  # fetch the complete manifest, including pictures the adapter missed
    if urls:
        if event_type != "photo" or len(urls) != len(types):
            return None
        if wire_type not in ("picture", "image") and not all(t == "image" or t in EXTENSIONS for t in types):
            return None
        return urls
    if event_type == "photo" and wire_type == "text":
        return None
    if event_type == "photo" or wire_type in ("picture", "image"):
        return [""]  # unresolved source, recover by the authenticated message ID
    return [] if wire_type in ("text", "richText") else None


def _download_one(home, source, resolve_code):
    from agent.history_commentary import _owning_home
    from gateway.platforms.base import cache_image_from_url
    if not isinstance(source, str) or not source:
        raise ValueError("image needs a fresh download location")
    url = source if urlsplit(source).scheme else resolve_code(source)
    if not url or urlsplit(url).scheme != "https":
        raise ValueError("image download location unavailable")
    with _owning_home(home):
        # Hermes bounds the stream and checks the destination including redirects.
        return Path(asyncio.run(cache_image_from_url(url, retries=0)))


def stage_incoming(home, message_id, sources, resolve_code, recover):
    """Prepare retry-stable files in the cache expected by the local session authority."""
    from agent.history_commentary import _owning_home
    from gateway.platforms.base import get_image_cache_dir
    from gateway.session_ingress_media import sniff_image_mime

    with _owning_home(home):
        cache = get_image_cache_dir().resolve()
    attachments = []
    message_key = hashlib.sha256(message_id.encode()).hexdigest()
    recovered = []
    try:
        if sources and all(not code for code in sources):
            recovered = recover(message_id)
            if len(sources) > 1 and len(sources) != len(recovered):
                raise ValueError("DingTalk image manifest differs from message")
            sources = [""] * len(recovered)
        if not 0 < len(sources) <= 10:
            raise ValueError("unexpected incoming image count")
        for i, source in enumerate(sources):
            prefix = f"dingtalk-{message_key}-{i}"
            candidates = [(cache / (prefix + ext), mime) for mime, ext in EXTENSIONS.items()]
            existing = next(((p, mime) for p, mime in candidates if p.is_file() and not p.is_symlink()), None)
            if existing:
                path, mime = existing
            else:
                if recovered:
                    staged = recovered[i]
                else:
                    try:
                        staged = _download_one(home, source, resolve_code)
                    except Exception:
                        recovered = recover(message_id)
                        if len(recovered) != len(sources):
                            raise ValueError("DingTalk image manifest differs from callback") from None
                        staged = recovered[i]
                try:
                    with staged.open("rb") as data:
                        mime = sniff_image_mime(data.read(16))
                    if mime not in EXTENSIONS:
                        raise ValueError("unsupported image content")
                    path = cache / (prefix + EXTENSIONS[mime])
                    os.replace(staged, path)
                finally:
                    staged.unlink(missing_ok=True)
            attachments.append({"path": str(path), "mime": mime})
        return attachments
    finally:
        for staged in recovered:
            staged.unlink(missing_ok=True)


def _resource_ids(message):
    # Current DWS returns each mediaId in a typed resourceRef. The message's `content`
    # mixes user-controlled text with its own attachment placeholders and is not a manifest.
    refs = [r for r in message.get("resourceRefs") or []
            if isinstance(r, dict) and r.get("resourceIdType") == "mediaId"
            and isinstance(r.get("resourceId"), str) and r["resourceId"]]
    # A native picture exposes both its typed original and a second, untyped alias.
    # DWS personal rich text can instead return only untyped image resources.
    originals = [r["resourceId"] for r in refs if r.get("contentType") == "image"]
    if originals:
        return originals
    ids = [r["resourceId"] for r in refs if not r.get("contentType")]
    if message.get("messageType") in ("image", "picture"):
        return ids[:1]
    return ids


def recover_from_dws(mirror, mid):
    from agent.history_commentary import _owning_home
    from gateway.platforms.base import cache_image_from_bytes, validate_inbound_media_size

    result = mirror.dws(["chat", "message", "list-by-ids", "--msg-ids", mid])
    chat = mirror.binding["chat_id"]
    matches = [msg for msg in (result.get("result") or {}).get("messages", [])
               if (msg.get("openMessageId") or msg.get("messageId")) == mid and msg.get("openConversationId") == chat]
    if len(matches) != 1:
        raise ValueError("no matching image message in the paired DM")
    ids = _resource_ids(matches[0])
    if not 0 < len(ids) <= 10:
        raise ValueError("DingTalk did not return the expected image references")
    paths = []
    try:
        with tempfile.TemporaryDirectory(dir=mirror.root) as tmp, _owning_home(mirror.home):
            for i, resource in enumerate(ids):
                name = f"download-{i}.bin"
                mirror.dws(["chat", "+messages-resource-download", "--message-id", mid, "--open-conversation-id", chat,
                            "--type", "mediaId", "--resource-id", resource, "--output", "./" + name], cwd=tmp)
                file = Path(tmp) / name
                validate_inbound_media_size(file.stat().st_size, media_type="image")
                paths.append(Path(cache_image_from_bytes(file.read_bytes())))
    except Exception:
        for staged in paths:
            staged.unlink(missing_ok=True)
        raise
    return paths


def prompt_fields(caption, attachments):
    from agent.context_references import format_reference_value
    from gateway.session_ingress_media import native_inputs_root

    # Before the transcript is committed, current desktop clients render only the pending
    # receipt's text. Use the same image directive/path as the durable attachment projection.
    root = native_inputs_root()
    refs = []
    for attachment in attachments:
        path = Path(attachment["path"])
        with path.open("rb") as data:
            digest = hashlib.file_digest(data, "sha256").hexdigest()
        refs.append("@image:" + format_reference_value(str(root / digest / path.name)))
    return {"text": "\n\n".join(filter(None, ("\n".join(refs), caption.rstrip()))), "attachments": attachments}

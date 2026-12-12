"""Deliver explicit Hermes media directives using the paired robot's native message types."""

import json
import os
import re
import secrets
import subprocess
import tempfile
import urllib.parse
import urllib.request
from io import BytesIO
from pathlib import Path

from . import files
from .images import DWS_IMAGE_BYTES, EXTENSIONS

IMAGE_SUFFIXES = frozenset({*EXTENSIONS.values(), ".jpeg"})
MAX_REPLY_BYTES = 4 * DWS_IMAGE_BYTES


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UploadRejected(ValueError):
    """The provider declined the upload before any chat message was posted."""


def _image_size(data):
    from PIL import Image

    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "GIF", "WEBP")) as image:
            return image.size
    except Image.DecompressionBombError:
        raise ValueError("image dimensions exceed the safe limit") from None


def capture(home, binding, text):
    """Return caption fragments interleaved with indexes into immutable image snapshots."""
    from agent.history_commentary import _owning_home
    from gateway.platforms.base import (
        MEDIA_TAG_CLEANUP_RE, _mask_media_scan_text, _normalize_media_tag_path, validate_media_delivery_path,
    )
    from gateway.session_ingress_media import _open_regular, sniff_image_mime

    chunks, snapshots, seen = [], [], set()
    offset = 0
    total = 0
    with _owning_home(home):
        for match in MEDIA_TAG_CLEANUP_RE.finditer(_mask_media_scan_text(text)):
            path = _normalize_media_tag_path(match["path"])
            if Path(path).suffix.lower() not in IMAGE_SUFFIXES:
                if not binding.get("sync_files"):
                    chunks.extend((text[offset:match.start()], "〔附件同步已关闭〕"))
                    offset = match.end()
                continue
            chunks.append(text[offset:match.start()])
            offset = match.end()
            if binding.get("sync_images") is not True:
                chunks.append("〔图片同步已关闭〕")
                continue
            safe = validate_media_delivery_path(path, session_key=binding.get("session_key", ""))
            if not safe:
                chunks.append("〔图片不可用〕")
                continue
            if safe in seen:
                continue
            seen.add(safe)
            try:
                with _open_regular(Path(safe)) as image:
                    size = os.fstat(image.fileno()).st_size
                    if not 0 < size <= DWS_IMAGE_BYTES or total + size > MAX_REPLY_BYTES:
                        raise ValueError("image size limit")
                    data = image.read(size + 1)
                mime = sniff_image_mime(data)
                if len(data) != size or mime not in EXTENSIONS:
                    raise ValueError("unsupported or changing image")
                _image_size(data)
            except (OSError, ValueError, SyntaxError):
                chunks.append("〔图片不可用〕")
                continue
            chunks.append(len(snapshots))
            snapshots.append((mime, data))
            total += size
    chunks.append(text[offset:])
    return chunks, snapshots


def render(chunks, sources):
    pieces = []
    for index, part in enumerate(chunks):
        if isinstance(part, str):
            pieces.append(part)
            continue
        # Keep the image token intact when a long, unspaced paragraph is split by byte length.
        left, right = chunks[index - 1], chunks[index + 1]
        if left and not left[-1].isspace():
            pieces.append("\n")
        pieces.append(f"![图片]({sources[part]})")
        if right and not right[0].isspace():
            pieces.append("\n")
    return "".join(pieces)


def _inline_source(opener, media_id, mime, data):
    # Some Markdown clients expect an HTTPS image. Use DingTalk's own rendition if it is
    # already available; the robot Markdown API also accepts the unmodified media ID.
    key = media_id[1:]
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        width, height = _image_size(data)
        url = f"https://static.dingtalk.com/media/{key}_{width}_{height}{EXTENSIONS[mime]}"
        try:
            with opener.open(urllib.request.Request(url, method="HEAD"), timeout=5) as response:
                if response.status == 200 and response.headers.get_content_type() == mime:
                    return url
        except OSError:
            pass
    return media_id


def _upload(opener, token, category, filename, mime, data):
    if hasattr(token, "upload"):
        return token.upload(category, filename, mime, data)
    # The media endpoint requires the application token in the query. Never forward it
    # on a redirect, put it in a chat URL or surface a request exception containing it.
    boundary = secrets.token_hex(24)
    headers = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"media\"; "
               f"filename=\"{files.name_of(filename)}\"\r\nContent-Type: {mime}\r\n\r\n")
    query = urllib.parse.urlencode({"access_token": token, "type": category})
    request = urllib.request.Request("https://oapi.dingtalk.com/media/upload?" + query,
                                     data=headers.encode() + data + f"\r\n--{boundary}--\r\n".encode(),
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with opener.open(request, timeout=30) as response:
            result = json.load(response)
    except (OSError, ValueError) as exc:
        raise RuntimeError("DingTalk media upload " + type(exc).__name__) from None
    code = result.get("errcode")
    media_id = result.get("media_id")
    if isinstance(code, int) and code != 0:
        raise UploadRejected(f"DingTalk media upload error {code}")
    if code != 0 or not isinstance(media_id, str) or not re.fullmatch(r"@[A-Za-z0-9_.~+/=-]+", media_id):
        raise ValueError("Invalid DingTalk media upload response")
    return media_id


def upload(token, mime, data):
    opener = urllib.request.build_opener(_NoRedirect())
    media_id = _upload(opener, token, "image", "image" + EXTENSIONS[mime], mime, data)
    return _inline_source(opener, media_id, mime, data)


def file_spans(home, text):
    from agent.history_commentary import _owning_home
    from gateway.platforms.base import (MEDIA_TAG_CLEANUP_RE, _extensionless_media_matches,
                                       _mask_media_scan_text, _normalize_media_tag_path)

    with _owning_home(home):
        masked = _mask_media_scan_text(text)
        found = [(m.start(), m.end(), _normalize_media_tag_path(m["path"]))
                 for m in MEDIA_TAG_CLEANUP_RE.finditer(masked)]
        found.extend((m.start(), end, path) for m, path, end in _extensionless_media_matches(masked))
    return sorted((a, b, path) for a, b, path in found if Path(path).suffix.lower() not in IMAGE_SUFFIXES)


def _video_audio_info(path, ffmpeg):
    # Limit probing to actual local media formats. No playlists, network protocols or remote streams.
    return [ffmpeg, "-nostdin", "-hide_banner", "-protocol_whitelist", "file,pipe",
            "-format_whitelist", "mov,mp3,wav,ogg,aac,amr,flac,matroska,webm,caf,avi,mpeg,m4v",
            "-i", str(path)]


def _prepare_player(opener, token, part, mime, ffmpeg, directory):
    kind, name, data = part
    ext = Path(name).suffix.lower()
    path = directory / ("source" + ext)
    path.write_bytes(data)
    command = _video_audio_info(path, ffmpeg)
    probe = subprocess.run(command, capture_output=True, timeout=30)
    info = probe.stderr.decode(errors="replace")
    duration = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
    if not duration:
        return None
    seconds = int(duration[1]) * 3600 + int(duration[2]) * 60 + float(duration[3])

    if kind == "audio" and "Audio:" in info:
        if ext not in (".mp3", ".amr"):
            if seconds * 8000 + 65536 >= files.MAX_BYTES:
                return None
            output = directory / "voice.mp3"
            subprocess.run([*command, "-map", "0:a:0", "-vn", "-ac", "1", "-b:a", "64k",
                            "-fs", str(files.MAX_BYTES + 1), str(output)], check=True, capture_output=True, timeout=90)
            if not 0 < output.stat().st_size < files.MAX_BYTES:
                return None
            name, mime, data = output.name, "audio/mpeg", output.read_bytes()
        voice = _upload(opener, token, "voice", name, mime, data)
        return "sampleAudio", {"mediaId": voice, "duration": str(max(1, round(seconds * 1000)))}

    if kind == "video" and "Video: h264" in info:
        cover = directory / "cover.jpg"
        subprocess.run([*command, "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=320:-2", str(cover)],
                       check=True, capture_output=True, timeout=40)
        pic = _upload(opener, token, "image", cover.name, "image/jpeg", cover.read_bytes())
        video = _upload(opener, token, "file", name, mime, data)
        return "sampleVideo", {"videoMediaId": video, "picMediaId": pic, "videoType": "mp4",
                               "duration": str(max(1, round(seconds)))}
    return None


def prepare_file(token, part):
    import mimetypes
    from speech.transcription.audio import _find_ffmpeg_binary

    kind, name, data = part
    opener = urllib.request.build_opener(_NoRedirect())
    ext = Path(name).suffix.lower()
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if kind == "audio" or (kind == "video" and ext == ".mp4"):
        ffmpeg = _find_ffmpeg_binary()
        if ffmpeg:
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    native = _prepare_player(opener, token, part, mime, ffmpeg, Path(tmp))
                except (UploadRejected, OSError, subprocess.SubprocessError):
                    native = None
                if native:
                    return native
    # An unsupported codec or a rejected voice upload can still be sent as its original file.
    media = _upload(opener, token, "file", name, mime, data)
    return "sampleFile", {"mediaId": media, "fileName": name, "fileType": ext.lstrip(".") or "file"}

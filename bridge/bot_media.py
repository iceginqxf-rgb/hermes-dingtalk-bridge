"""Capture explicitly published Hermes image directives and upload them as the paired robot."""

import json
import os
import re
import secrets
import urllib.parse
import urllib.request
from io import BytesIO
from pathlib import Path

from .images import DWS_IMAGE_BYTES, EXTENSIONS

IMAGE_SUFFIXES = frozenset({*EXTENSIONS.values(), ".jpeg"})
MAX_REPLY_BYTES = 4 * DWS_IMAGE_BYTES


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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


def upload(token, mime, data):
    # The media endpoint requires the application token in the query. Never forward it
    # on a redirect, put it in a chat URL or surface a request exception containing it.
    opener = urllib.request.build_opener(_NoRedirect())
    boundary = secrets.token_hex(24)
    headers = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"media\"; "
               f"filename=\"image{EXTENSIONS[mime]}\"\r\nContent-Type: {mime}\r\n\r\n")
    query = urllib.parse.urlencode({"access_token": token, "type": "image"})
    request = urllib.request.Request("https://oapi.dingtalk.com/media/upload?" + query,
                                     data=headers.encode() + data + f"\r\n--{boundary}--\r\n".encode(),
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with opener.open(request, timeout=30) as response:
            result = json.load(response)
    except (OSError, ValueError) as exc:
        raise RuntimeError("DingTalk image upload " + type(exc).__name__) from None
    code = result.get("errcode")
    media_id = result.get("media_id")
    if code != 0 or not isinstance(media_id, str) or not re.fullmatch(r"@[A-Za-z0-9_.~+/=-]+", media_id):
        raise ValueError(f"DingTalk image upload error {code if isinstance(code, int) else 'invalid response'}")
    return _inline_source(opener, media_id, mime, data)

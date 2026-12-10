"""Policy for audio, video and file attachments. Bytes are not transported by this module."""

import hashlib
import re
import unicodedata
from pathlib import Path

# Only these MIME types are admitted. The extension always comes from the admitted type, never the name.
EXTENSIONS = {
    "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/wav": ".wav", "audio/ogg": ".ogg",
    "video/mp4": ".mp4", "video/quicktime": ".mov",
    "application/pdf": ".pdf",
}
MAX_BYTES = 20 * 1024 * 1024
NAME_CHARS = 80


def enabled(binding):
    # Existing bindings and new pairings stay closed to these types until the owner opts in.
    return binding.get("sync_attachments") is True


def admitted(mime, size):
    return mime in EXTENSIONS and 0 < size <= MAX_BYTES


def safe_name(name, mime):
    """Return a plain filename whose extension is the one implied by the admitted MIME type."""
    base = re.split(r"[\\/]", str(name or ""))[-1]
    stem = Path(re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "_", base)).stem
    stem = unicodedata.normalize("NFC", stem).strip(" .")[:NAME_CHARS]
    return (stem or "attachment") + EXTENSIONS[mime]


def verified(data, ref):
    """The bytes must match the size and SHA-256 admitted with the attachment reference."""
    digest = ref.get("sha256")
    return (isinstance(digest, str) and ref.get("size") == len(data) and 0 < len(data) <= MAX_BYTES
            and hashlib.sha256(data).hexdigest() == digest)

"""A local first-page cover for a PDF received in the paired private chat."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LONG_EDGE = 640
MAC_RUNNER = "/usr/bin/osascript"


def has_pdf_header(path):
    with path.open("rb") as stream:
        return b"%PDF-" in stream.read(1024)


def renderer():
    if sys.platform == "darwin" and os.access(MAC_RUNNER, os.X_OK):
        return "macOS PDFKit"
    return shutil.which("pdftoppm")


def _complete_cover(path):
    if path.is_symlink() or not path.is_file() or not 4 < path.stat().st_size <= 2 * 1024 * 1024:
        return False
    with path.open("rb") as stream:
        start = stream.read(3)
        stream.seek(-2, os.SEEK_END)
        return start == b"\xff\xd8\xff" and stream.read(2) == b"\xff\xd9"


def first_page(path):
    """Publish a complete JPEG beside the immutable original. A cover is optional."""
    if path.suffix.lower() != ".pdf":
        return None
    try:
        if path.is_symlink() or not has_pdf_header(path):
            return None
        directory = path.parent / ".preview"
        if directory.is_symlink():
            return None
        directory.mkdir(mode=0o700, exist_ok=True)
        target = directory / "page-1.jpg"
        if _complete_cover(target):
            return target
        tool = renderer()
        if not tool:
            return None
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            output = Path(tmp) / target.name
            if tool == "macOS PDFKit":
                script = Path(__file__).with_name("pdf_first_page.js")
                args = [MAC_RUNNER, "-l", "JavaScript", str(script), str(path), str(output), str(LONG_EDGE)]
            else:
                args = [tool, "-f", "1", "-l", "1", "-singlefile", "-scale-to", str(LONG_EDGE),
                        "-jpeg", "-jpegopt", "quality=86", str(path), str(output.with_suffix(""))]
            subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=8)
            if _complete_cover(output):
                output.chmod(0o600)
                os.replace(output, target)
                return target
    except (OSError, subprocess.SubprocessError):
        pass
    return None

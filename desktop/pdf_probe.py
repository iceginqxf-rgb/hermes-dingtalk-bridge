"""Stage an offline DingTalk PDF for the stock Desktop transcript regression test."""

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

from agent.history_commentary import _owning_home
from bridge import files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="parent of the private test profile")
    parser.add_argument("--pdf", type=Path, default=Path(__file__).resolve().parents[1] / "tests/fixtures/two-pages.pdf")
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="pdf-replay-", dir=args.directory)).resolve()
    fixture = args.pdf.resolve(strict=True)

    def download(message_id, source, directory, index):
        return Path(shutil.copyfile(fixture, directory / "download")), fixture.name

    with _owning_home(root):
        [part] = files.stage_incoming(SimpleNamespace(home=root), "synthetic:pdf-replay", [{"kind": "file"}], download)
        if not part.get("cover"):
            raise SystemExit("No readable first page. Check the PDF and setup_bridge.py doctor.")
        fields = files.prompt_fields("[钉钉] PDF 验收", [part])
    with fixture.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    result = root / "wire.json"
    result.write_text(json.dumps({**part, **fields, "digest": digest}, ensure_ascii=False), encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()

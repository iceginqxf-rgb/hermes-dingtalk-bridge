"""Run the desktop regressions in a disposable, dependency-ready Hermes checkout."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
THREAD = Path("src/components/assistant-ui/thread")
HOOKS = Path("src/app/session/hooks")
SUITES = (
    HOOKS / "use-message-stream/gateway-event/session-info.test.ts",
    HOOKS / "use-message-stream/peer-user-prompt.test.tsx",
    HOOKS / "use-session-actions.test.tsx",
    HOOKS / "use-session-actions/transcript-provenance.test.ts",
    THREAD / "fork-marker.test.tsx",
    THREAD / "list.test.ts",
    THREAD / "response-group.test.tsx",
)


def check_coverage(report, stock):
    """A passing upstream suite may have silently lost the added bridge cases."""
    if not report.is_file():
        raise SystemExit("Missing Vitest JSON report. Check the reporter options for this version.")
    results = json.loads(report.read_text(encoding="utf-8"))["testResults"]
    # Vitest quotes interpolated object fields but not %s substitutions.
    passed = {
        case["title"].replace("'", "").replace('"', "")
        for suite in results for case in suite["assertionResults"]
        if case["status"] == "passed"
    }
    states = ["restored", "legacy"] if stock else ["restored", "legacy", "started"]
    required = {f"opens the original PDF from one {state} user turn" for state in states}
    if not stock:
        required.update({
            "keeps opaque external IDs through the memoized signature",
            "draws messages queued behind a turn above their own reply while it runs, then reads the stored row",
            "inserts a reconnecting input before the live assistant and reuses its persisted user row",
            "shows only the active admitted user even if an older prompt has identical text",
        })
        for channel in ("dingtalk", "feishu"):
            required.update({
                f"{channel} reuses a queued batch containing the same submission ID",
                f"{channel} shows the accepted prompt once before any assistant output",
                f"paints a remote user on warm attach before history or model output ({channel})",
                f"{channel} renders one bridged prompt before the reply and keeps the turn",
            })
        for name in ("钉钉", "飞书"):
            for state in ("started", "restored"):
                required.add(f"{name} {state} separates all media from the caption")
    if required - passed:
        raise SystemExit("Missing, skipped or renamed bridge cases. Review the test patch:\n"
                         + "\n".join(sorted(required - passed)))
    print(f"Verified {len(required)} required bridge cases.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Isolated Hermes source root with desktop dependencies installed")
    parser.add_argument("--stock", action="store_true", help="Only replay restored and legacy PDFs on a stock build")
    parser.add_argument("--pdf", type=Path, help="Optional test PDF instead of the synthetic fixture")
    args = parser.parse_args()
    root = args.source.expanduser().resolve(strict=True)
    desktop = root / "apps/desktop"
    runner = Path("node_modules/vitest/vitest.mjs")
    suites = () if args.stock else SUITES
    for path in (runner, HERE / "pdf-message.test.tsx", *suites):
        if not (desktop / path).is_file():
            parser.error(f"Missing {path}. Check the source layout and install workspace dependencies.")
    if not args.stock:
        check = subprocess.run(["sh", str(HERE / "check-live-bubble.sh"), str(root)],
                               text=True, stdout=subprocess.PIPE)
        if check.returncode or not check.stdout.startswith("present"):
            parser.error("Live patch not recognized. Use --stock for PDF checks, or review the new implementation.")
    env = os.environ.copy()
    paths = [str(HERE.parent), str(root), *env.get("PYTHONPATH", "").split(os.pathsep)]
    env["PYTHONPATH"] = os.pathsep.join(p for p in paths if p)
    for flag in ("BRIDGE_MEDIA_LAYOUT", "BRIDGE_PDF_LIVE_ROW"):
        env.pop(flag, None)
        if not args.stock:
            env[flag] = "1"
    with tempfile.TemporaryDirectory(prefix="bridge-replay-") as probe:
        cmd = [sys.executable, "-B", str(HERE / "pdf_probe.py"), probe]
        if args.pdf:
            cmd.extend(["--pdf", str(args.pdf.expanduser().resolve(strict=True))])
        env["BRIDGE_PDF_PROBE"] = subprocess.check_output(cmd, env=env, text=True).strip()
        # Relative imports in the fixture need this exact parent. Never replace a developer's test.
        with tempfile.NamedTemporaryFile(dir=desktop / THREAD, prefix="bridge-replay-",
                                         suffix=".test.tsx", delete=False) as test:
            path = Path(test.name)
        try:
            path.write_bytes((HERE / "pdf-message.test.tsx").read_bytes())
            # Both jsdom and node projects are needed. A project filter silently drops some suites.
            report = Path(probe) / "vitest.json"
            result = subprocess.run(
                ["node", str(runner), "run", "--maxWorkers=4", "--reporter=default",
                 "--reporter=json", f"--outputFile.json={report}",
                 *map(str, suites), str(path.relative_to(desktop))],
                cwd=desktop, env=env)
            if result.returncode:
                return result.returncode
            check_coverage(report, args.stock)
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())

"""A single damaged receipt cannot hide other attachments or undo visibility filters."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bridge import display, pairing


class DisplayRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.mirror = SimpleNamespace(home=self.home, binding={
            "session_key": "route", "session_id": "room", "principal": "owner"})
        self.plugin = "dingtalk-bridge"

    def test_plain_text_skips_route_decode_and_store(self):
        rid = pairing.native_request_id(self.plugin, "route", "dingtalk", "plain")
        rows = [{"role": "user", "text": "hello", "display_metadata": meta}
                for meta in ({"submission_id": rid}, json.dumps({"submission_id": rid}))]
        with patch.object(display.json, "loads", side_effect=AssertionError), \
                patch.object(pairing, "source_db", side_effect=AssertionError):
            self.assertIs(display.project(rows, self.mirror, self.plugin), rows)

    def test_crossed_platform_receipts_leave_filtered_text_alone(self):
        rows = []
        with closing(sqlite3.connect(self.home / "state.db")) as db, db:
            db.execute("CREATE TABLE session_admissions(principal_id,target_session_id,request_id,payload_json)")
            for route, client, label in (("dingtalk", "feishu", "飞书"), ("feishu", "dingtalk", "钉钉")):
                rid = pairing.native_request_id(self.plugin, "route", route, "same:id")
                text = f"@image:example.jpg\n\n[{label}] caption"
                payload = {"text": text, "surface_v1": {"client": {"name": client}}}
                db.execute("INSERT INTO session_admissions VALUES(?,?,?,?)", ("owner", "room", rid, json.dumps(payload)))
                rows.append({"role": "user", "text": text + " detail", "display_metadata": {"submission_id": rid}})
        self.assertEqual(display.project(rows, self.mirror, self.plugin), rows)

    def test_bad_receipts_are_isolated_across_platforms_and_batches(self):
        rows, expected = [], []
        with closing(sqlite3.connect(self.home / "state.db")) as db, db:
            db.execute("CREATE TABLE session_admissions(principal_id,target_session_id,request_id,payload_json)")
            for i in range(254):
                platform, tag = ("feishu", "飞书") if i % 2 else ("dingtalk", "钉钉")
                rid = pairing.native_request_id(self.plugin, "route", platform, str(i))
                text = f"@file:demo.pdf\n\n[{tag}] note {i}"
                encoded = json.dumps({"text": text, "surface_v1": {"client": {"name": platform}}})
                encoded = {1: "bad-json", 250: "[]", 251: '{"surface_v1": {"client": null}}'}.get(i, encoded)
                db.execute("INSERT INTO session_admissions VALUES(?,?,?,?)",
                           ("other" if i == 5 else "owner", "room", rid, encoded))
                visible = "@file:redacted" if i == 4 else text + "\nextra"
                rows.append({"role": "user", "text": visible, "display_metadata": {"submission_id": rid}})
                expected.append(visible if i in (1, 4, 5, 250, 251) else text)
        projected = display.project(rows, self.mirror, self.plugin)
        self.assertEqual([r["text"] for r in projected], expected)
        self.assertTrue(rows[-1]["text"].endswith("extra"))

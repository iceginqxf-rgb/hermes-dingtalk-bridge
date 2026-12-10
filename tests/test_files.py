"""Check the selected-file boundary, native DM receipts, and stable staged attachments."""
import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bridge import bot_media, file_hooks, files
from bridge.personal import PersonalMirror
from bridge.register import Bridge


class FileTraffic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        with sqlite3.connect(self.home / "state.db") as con:
            con.execute("CREATE TABLE session_admissions(seq,admission_id,target_session_id,payload_json,principal_id)")
        self.binding = dict(start_seq=0, session_id="s", principal="owner", sync_files=True, chat_id="dm",
                            bot_id="bot", robot_code="robot", sender_id="member", staff_id="staff", corp_id="org")
        self.inject = Mock(return_value=True)
        self.resolve = Mock()
        self.send_file = Mock(return_value=True)
        self.prepare = Mock(side_effect=lambda part: ("sampleFile", {"fileName":part[1]}))
        self.mirror = self.open()

    def open(self):
        return PersonalMirror(self.home, self.binding, lambda: ("s", "route"), Mock(return_value=True),
                              self.inject, Mock(), prepare_images=self.resolve, prepare_bot_file=self.prepare,
                              send_bot_file=self.send_file)

    def admit(self, text, seq=1, principal="owner", source="desktop"):
        with sqlite3.connect(self.home / "state.db") as con:
            con.execute("INSERT INTO session_admissions VALUES (?,?,?,?,?)",
                        (seq, str(seq), "s", json.dumps({"text":text, "surface_v1":{"client":{"kind":source}}}), principal))

    def pick(self, name, content):
        ref = "@file:" + name
        with patch.object(files, "snapshot", return_value=content):
            files.remember_pick(self.mirror, "s", dict(attached=True, ref_text=ref, path=name, name=name))
        return ref

    def test_file_chips_capture_original_and_suppress_exact_echo(self):
        first = self.pick("tone.mp3", b"clip")
        second = self.pick("report.pdf", b"document")
        self.admit(first + "\n" + second + "\n\ncaption")
        with self.mirror.db() as con:
            self.mirror.capture("s", con)
            self.assertEqual([tuple(x) for x in con.execute("SELECT kind,name,data FROM file_outbox ORDER BY seq")],
                             [("audio", "tone.mp3", b"clip"), ("file", "report.pdf", b"document")])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM selected_files").fetchone()[0], 0)
        self.mirror = self.open()
        def dws(args, body=None, cwd=None):
            if "--file" in args:
                self.assertEqual(args[args.index("--as") + 1], "user")
                self.assertEqual((Path(cwd) / args[args.index("--file") + 1]).read_bytes(), b"clip")
                self.mirror.callback("echo", "[语音]", [{"kind":"audio"}])
                self.mirror.callback("human", "[语音]", [{"kind":"audio"}])
                return {"ok":True, "sendReceipt":{"openTaskId":"receipt"}}
            return {"readyForMessageActions":True, "messageRef":{"openConversationId":"dm", "openMessageId":"echo"}}
        self.mirror.dws = dws
        self.mirror.tick()
        self.mirror.settle_callbacks()
        self.resolve.assert_called_once_with("human", [{"kind":"audio"}])
        self.inject.assert_called_once_with("human", "[语音]", attachments=self.resolve.return_value)

    def test_closed_selection_and_typed_or_expired_paths_do_not_upload(self):
        ref = self.pick("sample.pdf", b"document")
        self.admit(ref, 1, principal="someone")
        self.admit(ref, 2, source="dingtalk")
        self.admit("See this path\n\n" + ref, 3)
        self.admit("@file:some-other-file.pdf", 4)
        self.admit("Example line\n" + ref, 5)
        with self.mirror.db() as con:
            self.mirror.capture("s", con)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM file_outbox").fetchone()[0], 0)
            con.execute("UPDATE selected_files SET selected_at=?", (time.time() - 8 * 86400,))
            self.assertEqual(files.take_picks(con, "s", ref), (ref, []))

    def test_staging_keeps_files_separate_and_recovers_native_codec(self):
        def fetch(mid, source, directory, i):
            path = directory / "download"
            path.write_bytes([b"ID3audio", b"%PDF-1.4"][i])
            return path, source["name"]
        parts = [{"kind":"audio", "name":"voice.amr"}, {"kind":"file", "name":"../a.pdf"}]
        stored = files.stage_incoming(self.mirror, "msg", parts, fetch)
        second = files.stage_incoming(self.mirror, "msg", parts, Mock(side_effect=AssertionError))
        self.assertEqual(second, stored)
        self.assertEqual([(Path(s["path"]).name, Path(s["path"]).read_bytes()) for s in stored],
                         [("voice.mp3", b"ID3audio"), ("a.pdf", b"%PDF-1.4")])
        self.assertEqual(Path(stored[1]["path"]).stat().st_mode & 0o777, 0o600)

    def test_adapter_preserves_dm_and_leaves_other_senders_alone(self):
        adapter = SimpleNamespace(_extract_text=lambda raw: "")
        cleanup = file_hooks.watch_stream(adapter, self.mirror)
        service = Bridge(Mock(), self.home)
        service.personal = self.mirror
        for kind in ("audio", "video", "file"):
            raw = SimpleNamespace(message_type=kind, conversation_id="dm", sender_id="member", robot_code="robot",
                                  sender_staff_id="staff", extensions={"content":{"downloadCode":"opaque"}})
            src = SimpleNamespace(platform="dingtalk", chat_type="dm", user_id="member", chat_id="dm")
            text = adapter._extract_text(raw)
            event = SimpleNamespace(raw_message=raw, source=src, message_type="document", message_id=kind,
                                    text=text, media_urls=[], media_types=[])
            self.assertTrue(text)
            self.assertEqual(asyncio.run(service.on_dispatch(event))["action"], "skip")
            raw.conversation_id = "unrelated"
            self.assertEqual(adapter._extract_text(raw), "")
        cleanup()
        self.mirror.settle_callbacks()
        self.assertEqual(self.inject.call_count, 3)

    def test_robot_file_parts_order_restart_and_uncertain_post(self):
        self.admit("hello", 1, source="dingtalk")
        text = "before\nMEDIA:/a.pdf\nafter"
        with patch.object(bot_media, "file_spans", return_value=[(7,19,"/a.pdf")]), \
             patch.object(files, "snapshot", return_value=b"pdf") as snap:
            self.mirror.queue_reply("s","turn",text)
            self.mirror = self.open()
            self.mirror.queue_reply("s","turn",text)
            snap.assert_called_once()
        self.send_file.return_value = False
        for _ in range(4):
            self.mirror.tick()
        self.send_file.assert_called_once_with("sampleFile", {"fileName":"a.pdf"})
        with self.mirror.db() as con:
            self.assertEqual([tuple(r) for r in con.execute("SELECT kind,state FROM outgoing ORDER BY seq")],
                             [("bot","sent"), ("bot-attachment","bot-unknown"), ("bot","sent")])

    def test_mixed_rich_text_preserves_part_order_and_typed_resource_indexes(self):
        items = [{"text":"caption"}, {"type":"file","fileName":"a.pdf"}, {"type":"picture","pictureDownloadCode":"pic"},
                 {"type":"video","downloadCode":"clip"}, {"type":"file","fileName":"b.pdf"}]
        raw = SimpleNamespace(message_type="richText", rich_text=items)
        parts = files.incoming(raw)
        self.assertEqual([(p["kind"],p["index"]) for p in parts], [("file",0),("image",0),("video",0),("file",1)])
        self.assertEqual(parts[1]["code"], "pic")

    def test_oversize_callback_becomes_one_visible_notice_without_redownload(self):
        self.mirror.callback("large", "caption", [{"kind":"file"}])
        self.resolve.side_effect = files.AttachmentTooLarge()
        self.mirror.settle_callbacks()
        self.mirror.settle_callbacks()
        self.mirror.settle_callbacks()
        self.resolve.assert_called_once()
        self.inject.assert_called_once_with("large", "caption\n〔附件超过 20 MiB，无法同步〕")

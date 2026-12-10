"""Regression tests for the bridge’s display projection and native Markdown."""

import importlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


personal, speech, bridge = (importlib.import_module("bridge." + name) for name in ("personal", "speech", "register"))


class PublicSpeechTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = sqlite3.connect(self.home / "state.db")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY, admission_id, target_session_id, payload_json, principal_id);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, message_uid TEXT, display_identity BLOB,
                content TEXT, tool_calls TEXT, reasoning TEXT, codex_message_items TEXT, display_metadata TEXT,
                display_kind TEXT, display_order INTEGER, active INTEGER DEFAULT 1, compacted INTEGER DEFAULT 0);
        """)
        self.speak(1, "already on the desktop", tools=True)
        self.binding = {"principal": "owner", "start_seq": 0}
        self.sent = []
        self.mirror = self.open()
        self.cfg = patch("hermes_cli.config.load_config",
                         return_value={"display": {"interim_assistant_messages": True, "show_commentary": True}})
        self.config = self.cfg.start()
        self.addCleanup(self.cfg.stop)

    def open(self):
        return personal.PersonalMirror(self.home, self.binding, lambda: ("sid", "route"),
                                       lambda text: self.sent.append(text) or True,
                                       Mock(), Mock(), speech=speech)

    def speak(self, i, text, *, tools=False, role="assistant", sid="sid", kind=None, meta=None,
              items=None, order=None, uid=None):
        calls = '[{"function":{"name":"terminal","arguments":"secret command"}}]' if tools else None
        self.db.execute("""INSERT INTO messages(id,session_id,role,message_uid,content,tool_calls,reasoning,
                        codex_message_items,display_metadata,display_kind,display_order) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (i, sid, role, uid or str(i), text, calls, "private reasoning",
                         None if items is None else json.dumps(items), json.dumps(meta or {}), kind, order or i))
        self.db.commit()

    def test_poll_then_fast_final_then_restart(self):
        self.speak(2, "<think>private</think>第一段", tools=True)
        self.speak(3, "stdout", role="tool")
        self.speak(4, "", tools=True)
        self.speak(5, "widget", tools=True, kind="hidden")
        self.speak(6, "held", tools=True, meta={"commentary_withheld": True})
        self.speak(7, "wrong chat", tools=True, sid="elsewhere")
        self.speak(8, "rewritten history", tools=True, order=1)
        self.mirror.tick()
        self.assertEqual(self.sent, ["第一段"])
        self.speak(9, "第二段", tools=True, items=[])
        self.speak(10, "最终答复")
        self.mirror.queue_reply("sid", "turn", "最终答复")
        self.mirror.queue_reply("sid", "turn", "最终答复")
        self.mirror = self.open()
        self.speak(11, "第二段", tools=True, uid="9", order=9)
        for _ in range(4):
            self.mirror.tick()
        self.assertEqual(self.sent, ["第一段", "第二段", "最终答复"])

    def test_structured_commentary_and_profile_preferences(self):
        def item(phase, text):
            return {"role": "assistant", "type": "message", "phase": phase,
                    "content": [{"type": "output_text", "text": text}]}
        sidecar = [item("analysis", "scratchpad"), item("commentary", "公开发言")]
        self.speak(2, "model-facing draft", tools=True, items=sidecar)
        self.mirror.tick()
        self.assertEqual(self.sent, ["公开发言"])

        self.config.return_value["display"]["show_commentary"] = False
        self.speak(3, "disabled", tools=True, items=sidecar)
        self.speak(4, "disabled ordinary commentary", tools=True)
        self.mirror.tick()
        self.config.return_value["display"]["show_commentary"] = True
        self.speak(5, "公开发言\n\n最终", items=sidecar)
        self.mirror.tick()
        self.config.return_value["display"]["interim_assistant_messages"] = False
        self.speak(6, "off", tools=True)
        self.mirror.tick()
        self.assertEqual(self.sent, ["公开发言"])

    def test_interim_image_is_forwarded_by_the_robot_once(self):
        from bridge import bot_media
        self.binding["sync_images"] = True
        self.mirror.upload_bot_image = Mock(return_value="@progress")
        with patch.object(bot_media, "capture", return_value=(["", 0, ""], [("image/png", b"fixture")])):
            self.speak(2, "MEDIA:/result.png", tools=True)
            self.mirror.queue_reply("sid", "turn", "最终说明")
        self.mirror.tick()
        self.mirror.tick()
        self.assertEqual(self.sent, ["![图片](@progress)", "最终说明"])


class MarkdownTest(unittest.TestCase):
    def test_native_text_includes_normal_punctuation_and_paragraphs(self):
        for text in ("收到。🐈", "进度 2/3，稍等。\n下一步继续。", "第一段\n\n下一段",
                     "价格 2 * 3，版本 v1.4.1", "file_name.pdf", "https://example.org/a_b?a=1&b=2"):
            with self.subTest(text=text):
                self.assertEqual(list(bridge._robot_messages(text)), [("sampleText", {"content": text})])

    def test_short_formatted_replies_keep_markdown(self):
        for text in ("**收到**", "_完成_", "`command`", "## 标题", "1. 一项", "> 引用", "[说明](https://example.org)",
                     "~~完成~~", "第一列 | 第二列\n--- | ---\n一 | 二", r"字面符号 \*"):
            with self.subTest(text=text):
                [(key, payload)] = bridge._robot_messages(text)
                self.assertEqual((key, payload["text"]), ("sampleMarkdown", text))

    def test_long_unformatted_message_uses_bounded_native_bubbles(self):
        text = "天气转凉" * 900 + "。"
        messages = list(bridge._robot_messages(text))
        self.assertGreater(len(messages), 1)
        self.assertTrue(all(key == "sampleText" and len(p["content"].encode()) <= 4000 for key, p in messages))
        self.assertEqual("".join(p["content"] for _, p in messages), text)

    def test_image_next_to_long_unspaced_text_survives_chunking(self):
        from bridge.bot_media import render
        url = "https://static.dingtalk.com/media/example_640_360.png"
        for count in range(3910, 3990, 3):
            text = render(["a" * count, 0, "b" * 440], [url])
            chunks = list(bridge._robot_messages(text))
            self.assertEqual(sum(part["text"].count(f"![图片]({url})") for _, part in chunks), 1)

    def test_unchanged_short_document_and_empty_first_header(self):
        text = "开头\n\n## 结果\n\n| | 原先 | 现在 |\n| --- | --- | --- |\n| 速度 | 200 | **241** |\n\n尾段"
        self.assertEqual(list(bridge._robot_messages(text)), [("sampleMarkdown", {"title": "开头", "text": text})])

    def test_long_table_and_fence_preserve_rows_and_trailing_text(self):
        header = "| 编号 | 值 |\n| --- | --- |"
        rows = [f"| 行{i:04d} | **中文内容** |" for i in range(300)]
        fence = "\n\n```python\n" + ("print('中文')\n" * 300) + "```\n\n尾段"
        bodies = [p["text"] for _, p in bridge._robot_messages(header + "\n" + "\n".join(rows) + fence)]
        self.assertGreater(len(bodies), 2)
        self.assertTrue(all(len(body.encode()) <= 4000 for body in bodies))
        combined = "\n".join(bodies)
        for row in rows:
            self.assertEqual(combined.count(row), 1)
        for body in bodies:
            if "| 行" in body:
                self.assertIn(header, body)
            self.assertEqual(sum(line.startswith("```") for line in body.splitlines()) % 2, 0)
        self.assertEqual(combined.count("print('中文')"), 300)
        self.assertTrue(bodies[-1].endswith("尾段"))

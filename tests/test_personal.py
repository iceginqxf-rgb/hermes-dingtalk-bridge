"""Exercise personal-sender ordering and echo detection without contacting DingTalk."""

import importlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock


module = importlib.import_module("bridge.personal")


class PersonalSenderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.source = sqlite3.connect(self.home / "state.db")
        self.addCleanup(self.source.close)
        self.source.execute("CREATE TABLE session_admissions "
                            "(seq INTEGER PRIMARY KEY, admission_id, target_session_id, payload_json, principal_id)")
        self.inject = Mock(return_value=True)
        self.bot = Mock(return_value=True)
        self.binding = dict(start_seq=1, principal="owner", chat_id="dm", profile="bound", bot_id="example-bot")
        self.mirror = self.reopen()

    def reopen(self):
        return module.PersonalMirror(self.home, self.binding, lambda: ("room", "route"),
                                     self.bot, self.inject, lambda line: None)

    def admit(self, seq, body, principal="owner", **extra):
        payload = {"text": body, "surface_v1": {"client": {"kind": "desktop"}}, **extra}
        self.source.execute("INSERT INTO session_admissions VALUES (?,?,?,?,?)",
                            (seq, f"admission-{seq}", "room", json.dumps(payload), principal))
        self.source.commit()

    def test_early_echo_and_simultaneous_native_message_with_identical_text(self):
        self.admit(1, "before deployment")
        self.admit(2, "same")
        self.admit(3, "hidden", display_v1={"kind": "hidden"})
        self.admit(4, "other person", principal="foreign")
        self.admit(5, "automation", local_automation_v1={"owner": "room"})
        self.admit(6, "bot", cli_turn_v1={"turn_author": {"id": "bot:another", "is_bot": True}})
        self.mirror.queue_reply("room", "turn", "reply")
        self.mirror.queue_reply("room", "turn", "reply")

        def dws(args, body=None):
            if body is not None:
                self.assertEqual(body, "same")
                for mid in ("own-echo", "manual"):
                    self.assertEqual(self.mirror.callback(mid, body), "personal-mirror-awaiting-receipt")
                return {"ok": True, "sendReceipt": {"openTaskId": "task"}}
            return {"readyForMessageActions": True, "messageRef": {"openConversationId": "dm",
                                                                   "openMessageId": "own-echo"}}

        self.mirror.dws = dws
        self.mirror.tick()
        self.mirror.tick()
        self.inject.assert_called_once_with("manual", "same")
        self.bot.assert_called_once_with("reply")
        self.mirror = self.reopen()
        self.assertEqual(self.mirror.callback("own-echo", "same"), "personal-mirror-confirmed")
        self.assertEqual(self.mirror.callback("manual", "same"), "personal-native-seen")
        self.assertFalse(self.mirror.tick())
        self.inject.assert_called_once()
        with self.mirror.db() as con:
            self.assertEqual([row[0] for row in con.execute("SELECT kind FROM outgoing ORDER BY seq")],
                             ["user", "bot"])

    def test_reopen_retries_pre_upgrade_callbacks_under_their_original_identity(self):
        with self.mirror.db() as con:
            con.execute("ALTER TABLE deferred DROP COLUMN human_submit")
            con.execute("INSERT INTO deferred(message_id,body,through_seq) VALUES ('old','same',0)")
        self.mirror = self.reopen()
        self.mirror.callback("new", "same")
        self.mirror.settle_callbacks()
        self.assertEqual(self.inject.call_count, 2)
        self.inject.assert_any_call("old", "same", legacy=True)
        self.inject.assert_any_call("new", "same")
        self.mirror.callback("new", "same")
        self.mirror.settle_callbacks()
        self.assertEqual(self.inject.call_count, 2)

    def test_incoming_human_submission_is_not_sent_back_to_dingtalk(self):
        self.admit(2, "same", surface_v1={"client": {"name": "dingtalk"}})
        with self.mirror.db() as con:
            self.mirror.capture("room", con)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0], 0)

    def test_ambiguous_send_reuses_key_and_two_identical_submissions_get_distinct_keys(self):
        self.admit(2, "repeat")
        self.admit(3, "repeat")
        attempts = []

        def dws(args, body=None):
            if body is None:
                task = args[args.index("--open-task-id") + 1]
                return {"readyForMessageActions": True, "messageRef": {"openConversationId": "dm",
                                                                       "openMessageId": "message-" + task}}
            op = args[args.index("--idempotency-key") + 1]
            attempts.append(op)
            if len(attempts) == 1:
                raise RuntimeError("send acknowledgement lost")
            return {"ok": True, "sendReceipt": {"openTaskId": op}}

        self.mirror.dws = dws
        self.mirror.tick()
        self.mirror = self.reopen()
        self.mirror.dws = dws
        with self.mirror.db() as con:
            con.execute("UPDATE outgoing SET next_try=0")
        self.mirror.tick()
        self.mirror.tick()
        self.assertEqual(len(attempts), 3)
        self.assertEqual(attempts[0], attempts[1])
        self.assertNotEqual(attempts[1], attempts[2])
        self.inject.assert_not_called()


if __name__ == "__main__":
    unittest.main()

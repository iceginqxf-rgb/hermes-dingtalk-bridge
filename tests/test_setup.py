"""Exercise the onboarding and runtime entry points against an isolated profile and fake DWS."""

import asyncio
import io
import importlib.util
import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import setup_bridge as setup
from bridge import pairing
from bridge.register import Bridge


class Enrollment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = pairing.data_dir(self.home)
        (self.home / "config.yaml").write_text("{}")
        (self.home / ".env").write_text("DINGTALK_CLIENT_ID=fixture-bot\nDINGTALK_CLIENT_SECRET=fixture-only\n")
        self.src = sqlite3.connect(self.home / "state.db")
        self.addCleanup(self.src.close)
        self.src.executescript("""
          CREATE TABLE sessions(id,session_key,source,created_source,chat_type,archived);
          INSERT INTO sessions VALUES ('room','local:dm:room','local','desktop','dm',0),
            ('other','local:dm:other','local','desktop','dm',0);
          CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY,admission_id,principal_id,target_session_id,payload_json);
          CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id,role,content,display_identity,message_uid,
            tool_calls,codex_message_items,display_metadata,display_order,active,compacted,display_kind);
        """)
        self.dws = self.home / "dws"
        self.dws.write_text("""#!/usr/bin/env python3
import sys, json
args = sys.argv[1:]
if args[:2] == ['profile','list']:
    data = {'profiles':[{'profile':'corp:user','corpId':'corp','userId':'user'}]}
elif args[:3] == ['chat','bot','find']:
    assert '--profile' in args and args[args.index('--profile')+1] == 'corp:user'
    data = {'result':{'bots':[{'name':'Example','botOpenDingTalkId':'bot-id'}]}}
elif args[:2] == ['chat','+conversation-info']:
    assert '--profile' in args and args[args.index('--open-dingtalk-id')+1] == 'bot-id'
    data = {'result':{'conversationInfo':{'singleChat':True,'openConversationId':'dm-id'}}}
else:
    sys.exit(2)
print(json.dumps(data))
""")
        self.dws.chmod(0o700)
        self.action("install")
        self.bridge = Bridge(Mock(), self.home)
        self.bridge.in_gateway = False
        self.addCleanup(self.bridge.close)

    def action(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            result = setup.main(["--home", str(self.home), "--dws", str(self.dws), *args])
        self.assertEqual(result, 0)
        return out.getvalue()

    def begin(self):
        return self.action("pair", "--bot", "Example").splitlines()[-1]

    def admit(self, text, principal="human", session="room", **extra):
        payload = {"text": text, "surface_v1": {"client": {"kind": "desktop"}}, **extra}
        self.src.execute("INSERT INTO session_admissions(admission_id,principal_id,target_session_id,payload_json)"
                         " VALUES (?,?,?,?)", ("local-" + text, principal, session, json.dumps(payload)))
        self.src.commit()

    def event(self, text, mid="challenge", *, src=None, raw=None, **fields):
        source = dict(platform="dingtalk", chat_type="dm", user_id="sender", user_id_alt="user", chat_id="dm-id")
        message = dict(sender_staff_id="user", sender_corp_id="corp", robot_code="fixture-bot", message_type="text")
        args = dict(text=text, source=SimpleNamespace(**(source | (src or {}))),
                    raw_message=SimpleNamespace(**(message | (raw or {}))), message_id=mid, message_type="text")
        return asyncio.run(self.bridge.on_dispatch(SimpleNamespace(**(args | fields))))

    def pair(self):
        code = self.begin()
        self.assertIsNone(self.event("普通新消息"))
        self.admit(code)
        self.assertEqual(self.event(code)["reason"], "pairing-confirmed")
        self.action("finish")
        return code

    def test_fresh_install_bind_and_bidirectional_text_without_history_replay(self):
        self.admit("old history")
        self.assertIn("配置", self.action("doctor"))
        code = self.pair()
        self.assertIn("已经完成", self.action("finish"))
        self.assertEqual(stat.S_IMODE((self.root / "personal.json").stat().st_mode), 0o600)
        self.assertFalse((self.root / "pairing.json").exists())
        self.assertEqual(self.event(code)["reason"], "pairing-confirmed")
        self.assertIsNone(self.event("photo", message_type="photo"))
        self.assertIsNone(self.event("caption", media_urls=["fixture-media"]))
        self.assertIsNone(self.event("audio", raw={"message_type": "audio"}))
        self.assertIsNone(self.event("outsider", src={"user_id": "different"}))
        self.assertIsNone(self.event("foreign", raw={"sender_corp_id": "other-corp"}))
        self.assertIsNone(self.event("group", src={"chat_type": "group"}))
        self.assertEqual(self.event("new DM", "ding-1")["reason"], "personal-native-queued")
        personal = self.bridge.personal
        personal.inject = Mock(return_value=True)
        personal.settle_callbacks()
        self.assertEqual(self.event("new DM", "ding-1")["reason"], "personal-native-seen")
        personal.inject.assert_called_once_with("ding-1", "new DM")
        self.admit("new Desktop prompt")
        self.admit("other room", session="other")
        self.admit("image caption", attachments_v1=[{"type":"image"}])
        self.bridge.on_final("other", "wrong chat", "turn")
        self.bridge.on_final("room", "answer", "turn")
        with personal.db() as con:
            self.assertEqual([tuple(r) for r in con.execute("SELECT kind,body FROM outgoing ORDER BY seq")],
                             [("user", "new Desktop prompt"), ("bot", "answer")])
        self.assertIn("配对已完成", self.action("status"))
        self.src.execute("UPDATE sessions SET archived=1 WHERE id='room'")
        self.src.commit()
        self.assertEqual(self.bridge.target(), (None, None))

    def test_desktop_can_pair_the_existing_cli_created_bot_chat(self):
        self.src.execute("ALTER TABLE sessions ADD COLUMN title TEXT")
        self.src.execute("UPDATE sessions SET created_source='cli'")
        self.src.execute("UPDATE sessions SET title='Bot Chat' WHERE id='room'")
        self.src.commit()
        code = self.begin()
        self.event(code)
        self.admit(code, session="other")
        self.admit(code, session="room", surface_v1={"client": {"kind": "cli"}})
        with self.assertRaises(pairing.SetupError):
            pairing.finish(self.home)
        self.admit(code, session="room")
        self.assertTrue(pairing.finish(self.home))
        self.assertEqual(pairing.read_json(self.root / "personal.json")["session_id"], "room")

    def test_wrong_account_robot_chat_and_automation_cannot_enroll(self):
        code = self.begin()
        self.assertEqual(self.begin(), code)
        for attr in ({"src":{"chat_id":"different"}}, {"raw":{"sender_staff_id":"another"}},
                     {"raw":{"robot_code":"other"}}, {"raw":{"sender_corp_id":"other"}},
                     {"src":{"platform":"other"}}):
            self.assertIsNone(self.event(code, **attr))
        self.assertIsNone(self.event("incorrect"))
        with self.assertRaises(pairing.SetupError):
            pairing.finish(self.home)
        self.event(code)
        self.admit(code, surface_v1={"client":{"name":"dingtalk"}})
        self.admit(code, local_automation_v1={"owner":"human"})
        self.admit(code, display_v1={"kind":"hidden"})
        with self.assertRaises(pairing.SetupError):
            pairing.finish(self.home)
        self.admit(code)
        self.admit(code, session="other")
        with self.assertRaises(pairing.SetupError):
            pairing.finish(self.home)
        self.assertFalse((self.root / "personal.json").exists())

    def test_expiry_refresh_requires_both_new_confirmations(self):
        code = self.begin()
        self.event(code)
        self.admit(code)
        with patch("bridge.pairing.time.time", return_value=10**11):
            with self.assertRaises(pairing.SetupError):
                pairing.finish(self.home)
            next_code = self.begin()
            self.assertNotEqual(code, next_code)
            self.assertIsNone(self.event(code))
            self.event(next_code)
            with self.assertRaises(pairing.SetupError):
                pairing.finish(self.home)

    def load_plugin(self, folder, *, manifest_path=None):
        name = "installed_bridge_fixture_" + uuid4().hex
        spec = importlib.util.spec_from_file_location(name, folder / "__init__.py",
                                                      submodule_search_locations=[str(folder)])
        plugin = importlib.util.module_from_spec(spec)
        self.addCleanup(lambda: [sys.modules.pop(k, None) for k in list(sys.modules)
                                 if k == name or k.startswith(name + ".")])
        sys.modules[name] = plugin
        spec.loader.exec_module(plugin)
        hooks, unload = {}, []
        ctx = SimpleNamespace(plugin_id="dingtalk-bridge", register_hook=hooks.__setitem__, on_unload=unload.append)
        if manifest_path:
            ctx.manifest = SimpleNamespace(path=str(manifest_path))
        with patch.dict(os.environ, {"HERMES_HOME":str(self.home / "unrelated"), "_HERMES_GATEWAY":"0"}):
            plugin.register(ctx)
        self.addCleanup(unload[0])
        return hooks

    def test_installed_plugin_registers_and_pairs_using_its_own_home(self):
        hooks = self.load_plugin(self.home / "plugins/dingtalk-bridge")
        self.bridge = hooks["pre_gateway_dispatch"].__self__
        self.assertEqual(self.bridge.home, self.home)
        hint = hooks["pre_llm_call"]
        self.assertIsNone(hint(session_id="room"))
        self.pair()
        hooks["post_llm_call"](session_id="room", assistant_response="hello", turn_id="turn")
        self.assertIn("MEDIA:", hint(session_id="room")["context"])
        self.assertIsNone(hint(session_id="other"))
        with patch.dict(self.bridge.personal.binding, sync_images=False, sync_files=False):
            self.assertIsNone(hint(session_id="room"))
        self.assertEqual(self.bridge.target(), ("room", "local:dm:room"))
        with self.bridge.personal.db() as con:
            self.assertEqual(con.execute("SELECT body FROM outgoing").fetchone()[0], "hello")

    def test_link_migration_reuses_the_profile_and_can_roll_back(self):
        self.pair()
        dest = self.home / "plugins" / setup.PLUGIN
        original = self.home / "backup"
        binding = (self.root / "personal.json").read_bytes()
        with self.assertRaisesRegex(pairing.SetupError, "保留原安装"):
            setup.install(self.home, link=True)
        self.assertFalse(dest.is_symlink())
        dest.rename(original)
        self.action("install", "--link")
        self.assertTrue(dest.is_symlink())
        self.assertEqual(dest.resolve(), setup.SOURCE)
        self.assertIn("共享软链接", self.action("status"))
        self.assertIn("已链接", self.action("install", "--link"))
        # Even if Python reports a physical source path, the manifest keeps the profile.
        hooks = self.load_plugin(dest.resolve(), manifest_path=dest)
        mirror = hooks["pre_gateway_dispatch"].__self__.personal
        self.assertEqual(mirror.dbfile, self.root / "delivery.sqlite")
        hooks["post_llm_call"](session_id="room", assistant_response="one reply", turn_id="turn")
        dest.unlink()
        original.rename(dest)
        self.assertIn("独立目录", self.action("status"))
        restored = self.load_plugin(dest)["pre_gateway_dispatch"].__self__.personal
        with restored.db() as con:
            self.assertEqual([r[0] for r in con.execute("SELECT body FROM outgoing")], ["one reply"])
        self.assertEqual((self.root / "personal.json").read_bytes(), binding)

    def test_link_without_manifest_keeps_the_logical_path(self):
        dest = self.home / "plugins" / setup.PLUGIN
        dest.rename(self.home / "backup")
        self.action("install", "--link")
        self.assertEqual(self.load_plugin(dest)["pre_gateway_dispatch"].__self__.home, self.home)

    def test_registration_rejects_ambiguous_or_unrelated_paths(self):
        from bridge.register import _profile_home
        for folder in (setup.SOURCE, Path("plugins") / setup.PLUGIN, self.home / "plugins" / setup.PLUGIN):
            with self.subTest(folder=folder), self.assertRaises(pairing.SetupError):
                _profile_home(SimpleNamespace(manifest=SimpleNamespace(path=str(folder))))

    def test_install_never_replaces_an_unrelated_or_broken_link(self):
        dest = self.home / "plugins" / setup.PLUGIN
        original = self.home / "original"
        dest.rename(original)
        for target, label in ((original, "其他位置"), (self.home / "missing", "失效")):
            dest.symlink_to(target)
            self.assertIn(label, self.action("status"))
            for link in (False, True):
                with self.assertRaisesRegex(pairing.SetupError, "软链接"):
                    setup.install(self.home, link=link)
                self.assertEqual(os.readlink(dest), str(target))
            dest.unlink()

    def test_legacy_receivers_block_install_before_writing_files(self):
        dest = self.home / "plugins" / setup.PLUGIN
        dest.rename(self.home / "original")
        self.root.mkdir(parents=True, exist_ok=True)
        for filename, data in (("personal.json", {"binding_version": 1, "dws_ingress": {}}),
                               ("feishu.json", {"ingress": "hermes"})):
            with self.subTest(filename=filename):
                path = self.root / filename
                pairing.write_private(path, data)
                before = path.read_bytes()
                self.assertIn("需迁移", self.action("status"))
                with self.assertRaisesRegex(pairing.SetupError, "需迁移"):
                    setup.install(self.home)
                self.assertFalse(dest.exists())
                self.assertEqual(path.read_bytes(), before)
                path.unlink()
        self.action("install")
        self.assertTrue((dest / "plugin.yaml").is_file())

    def test_repeat_install_preserves_files_and_binding(self):
        self.pair()
        before = (self.root / "personal.json").read_bytes()
        self.assertIn("相同版本", self.action("install"))
        custom = self.home / "plugins/dingtalk-bridge/register.py"
        custom.write_text("# local customizations")
        with self.assertRaises(pairing.SetupError):
            setup.install(self.home)
        self.assertEqual(custom.read_text(), "# local customizations")
        self.assertEqual((self.root / "personal.json").read_bytes(), before)

    def test_image_consent_can_change_without_resetting_an_existing_binding(self):
        self.pair()
        path = self.root / "personal.json"
        original = pairing.read_json(path)
        self.assertIs(original.pop("sync_images"), True)
        pairing.write_private(path, original)  # a 1.0 enrollment never opted into images
        self.assertIn("已关闭", self.action("status"))
        self.admit("already in the chat at opt-in")
        floor = self.src.execute("SELECT MAX(seq) FROM session_admissions").fetchone()[0]
        for setting, expected in (("on", True), ("on", True), ("off", False)):
            self.action("images", setting)
            self.assertEqual(pairing.read_json(path), {**original, "sync_images":expected, "images_start_seq":floor})
            self.admit("a new message " + str(self.src.total_changes))

    def test_ambiguous_account_requires_selection_and_group_fails_closed(self):
        args = SimpleNamespace(dws=str(self.dws), account=None, bot=None, bot_id="bot-id", robot_code=None)
        accounts = [{"profile":i+":user", "corpId":i, "userId":"user"} for i in ("one","two")]
        with patch("setup_bridge.query", return_value={"profiles":accounts}):
            with self.assertRaises(pairing.SetupError):
                setup.selection(self.home, args)
        args.account = "two:user"
        with patch("setup_bridge.query", side_effect=[{"profiles":accounts},{"result":{"conversationInfo":{
                "singleChat":False,"openConversationId":"group"}}}]):
            with self.assertRaises(pairing.SetupError):
                setup.selection(self.home, args)

    def test_shared_gateway_default_credentials_are_not_used_by_other_profile(self):
        (self.home / ".env").unlink()
        with patch.dict(os.environ, {"HERMES_HOME":str(self.home / "another"), "DINGTALK_CLIENT_SECRET":"fixture"}):
            self.assertIsNone(pairing.profile_setting(self.home, "DINGTALK_CLIENT_SECRET"))

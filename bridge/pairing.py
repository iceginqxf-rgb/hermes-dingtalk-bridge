"""Two-ended enrollment. The gateway observes the DM; the CLI verifies the local user admission."""

import fcntl
import json
import os
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

PREFIX = "Hermes 配对 "
TTL = 15 * 60


class SetupError(Exception):
    """An actionable local setup error safe to show to the operator."""


def data_dir(home):
    return home / "plugin-data" / "dingtalk-bridge"


def profile_setting(home, name):
    try:
        lines = (home / ".env").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    for line in reversed(lines):
        key, sep, val = line.strip().removeprefix("export ").partition("=")
        if sep and key.strip() == name:
            return val.strip().strip("\"'")
    process_home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser().resolve()
    return os.environ.get(name) if process_home == home.resolve() else None


@contextmanager
def locked(home):
    root = data_dir(home)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "pair.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield root


def read_json(path):
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def check_dingtalk(binding, *, migrating=False):
    if "dws_ingress" not in binding:
        return  # Native Stream during pairing or for shared applications.
    settings = binding["dws_ingress"]
    if not isinstance(settings, dict):
        raise SetupError("无法识别钉钉收件配置，请核对原绑定。")
    receiver = settings.get("receiver", "cli")
    if receiver != "robot" and not (migrating and receiver == "cli"):
        raise SetupError("钉钉收件配置需迁移。请先按安装说明第 6 步执行 dingtalk robot 或恢复原生收件。")
    start = settings.get("start_sec")
    if (type(start) is not int or start <= 0 or not settings.get("app_id")
            or not settings.get("open_id") or settings["open_id"] == binding.get("bot_id")):
        raise SetupError("钉钉收件配置不完整，请核对原账号、应用和起始时间。")


def check_feishu(binding, *, migrating=False):
    ingress = binding.get("ingress", "cli")
    if ingress != "cli" and not (migrating and ingress == "hermes"):
        raise SetupError("飞书收件配置需迁移。请先检查原连接，再按安装说明第 7 步执行 feishu --profile <名称> --use-cli。")


def write_private(path, value):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def source_db(home):
    return sqlite3.connect((home / "state.db").as_uri() + "?mode=ro", uri=True, timeout=3)


def native_request_id(plugin_id, session_key, platform, message_id):
    route = ["plugin", plugin_id, session_key]
    if platform != "dingtalk":
        route.append(platform)
    return json.dumps([*route, message_id], separators=(",", ":"))


def human_text(payload, *, with_images=False):
    client = (payload.get("surface_v1") or {}).get("client") or {}
    author = (payload.get("cli_turn_v1") or {}).get("turn_author") or {}
    if client.get("kind") not in ("desktop", "mobile", "webapp"):
        return None
    if (payload.get("display_v1") or {}).get("kind") == "hidden" or author.get("is_bot") or str(author.get("id", "")).startswith("bot:"):
        return None
    attachments = payload.get("attachments_v1")
    if attachments:
        from .images import EXTENSIONS
        if (not with_images or not isinstance(attachments, dict) or not attachments.get("media_types")
                or any(m not in EXTENSIONS for m in attachments["media_types"])):
            return None
    if any(payload.get(k) for k in ("local_automation_v1", "unattended", "turn_origin", "images", "attachments", "media", "image_urls")):
        return None
    text = payload.get("text")
    return text if isinstance(text, str) and (text.strip() or (with_images and payload.get("attachments_v1"))) else None


def begin(home, selection):
    with locked(home) as root:
        if (root / "personal.json").exists() or (root / "delivery.sqlite").exists():
            raise SetupError("这个目录已有绑定或投递账本。请用 status 查看，换绑请使用独立 profile。")
        path = root / "pairing.json"
        pending = read_json(path)
        if pending.get("expires", 0) > time.time():
            if pending.get("selection") != selection:
                raise SetupError("另一组配对正在等待确认。请在原配对过期后重新选择。")
            return pending["phrase"]
        with closing(source_db(home)) as src:
            seq = src.execute("SELECT COALESCE(MAX(seq),0) FROM session_admissions").fetchone()[0]
        phrase = PREFIX + secrets.token_hex(8)
        write_private(path, dict(selection=selection, phrase=phrase, expires=time.time() + TTL, since=seq))
        return phrase


def observe(home, text, source, raw, message_id):
    """Return true only for a verified challenge in the chosen robot DM."""
    if not text.startswith(PREFIX) or not message_id:
        return False
    with locked(home) as root:
        path = root / "pairing.json"
        p = read_json(path)
        if p.get("expires", 0) <= time.time() or p.get("phrase") != text:
            return False
        s = p["selection"]
        staff = getattr(raw, "sender_staff_id", None) or getattr(source, "user_id_alt", None)
        sender = getattr(source, "user_id", None)
        if not sender or staff != s["staff_id"] or getattr(source, "chat_id", None) != s["chat_id"]:
            return False
        if getattr(raw, "robot_code", None) != s["robot_code"]:
            return False
        if getattr(raw, "sender_corp_id", None) not in (None, "", s["corp_id"]):
            return False
        p["sender_id"] = sender
        p["pair_message_id"] = message_id
        write_private(path, p)
        return True


def finish(home):
    with locked(home) as root:
        path = root / "personal.json"
        if path.exists():
            if read_json(path).get("binding_version") != 1:
                raise SetupError("发现其他版本的绑定。请按维护文档处理。")
            return False
        pending_path = root / "pairing.json"
        p = read_json(pending_path)
        if p.get("expires", 0) <= time.time():
            raise SetupError("配对尚未开始或已过期，请重新执行 pair。")
        if not p.get("sender_id"):
            raise SetupError("还未收到所选钉钉机器人私聊中的本人确认。请检查 Stream、允许用户和插件启用状态。")
        with closing(source_db(home)) as src:
            src.execute("BEGIN")
            # A profile's registered Bot Chat may have been created before Desktop adopted it.
            # Keep the desktop-origin rule on older databases without a title registry.
            registered = None
            if any(row[1] == "title" for row in src.execute("PRAGMA table_info(sessions)")):
                named = src.execute("SELECT id FROM sessions WHERE title='Bot Chat' AND archived=0 "
                                    "AND source='local' AND chat_type='dm' LIMIT 2").fetchall()
                if len(named) == 1:
                    registered = named[0][0]
            rows = src.execute("""
                SELECT s.id, s.session_key, a.principal_id, a.payload_json
                FROM session_admissions a JOIN sessions s ON s.id=a.target_session_id
                WHERE a.seq>? AND s.archived=0 AND s.source='local'
                  AND (s.created_source='desktop' OR (s.created_source='cli' AND s.id=?))
                  AND s.chat_type='dm' AND s.session_key IS NOT NULL
            """, (p["since"], registered))
            matches = {(sid, key, principal) for sid, key, principal, raw in rows
                       if key and principal and human_text(json.loads(raw)) == p["phrase"]}
            if len(matches) != 1:
                raise SetupError("需要在一个 Hermes Bot Chat 由本人单独发送完整配对口令。若发到了多个会话，请等口令过期再试。")
            sid, key, principal = matches.pop()
            seq = src.execute("SELECT COALESCE(MAX(seq),0) FROM session_admissions").fetchone()[0]
            mid = src.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
        binding = dict(p["selection"], binding_version=1, sync_images=True, session_id=sid, session_key=key,
                       principal=principal, sender_id=p["sender_id"], pair_message_id=p["pair_message_id"],
                       start_seq=seq, start_message_id=mid)
        write_private(path, binding)
        pending_path.unlink(missing_ok=True)
        return True

#!/usr/bin/env python3
"""Install into an existing Hermes profile and enroll its first pair of conversations."""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from bridge import dws_transport, pairing, pdf_preview, robot_stream
from bridge.pairing import SetupError

PLUGIN = "dingtalk-bridge"
FILES = ("__init__.py", "plugin.yaml", "bot_media.py", "corrections.py", "display.py", "feishu.py", "feishu_reactions.py",
         "dws_inbox.py", "dws_transport.py", "feishu_transport.py", "file_hooks.py", "files.py", "images.py", "pairing.py",
         "pdf_preview.py", "pdf_first_page.js", "personal.py", "register.py", "robot_stream.py", "speech.py")
SOURCE = Path(__file__).resolve().parent / "bridge"
SCHEMA = {
    "sessions": "id session_key source created_source chat_type archived",
    "session_admissions": "seq admission_id principal_id target_session_id payload_json",
    "messages": "id session_id role content display_identity message_uid tool_calls codex_message_items "
                "display_metadata display_order active compacted display_kind",
}


def check_home(home):
    if not (home / "config.yaml").is_file() or not (home / "state.db").is_file():
        raise SetupError("找不到该 profile 的 config.yaml 和 state.db。请先在 Hermes 打开目标 Bot Chat。")


def check_schema(home):
    with closing(pairing.source_db(home)) as con:
        for table, columns in SCHEMA.items():
            found = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            missing = set(columns.split()) - found
            if missing:
                raise SetupError(f"当前 Hermes 缺少 {table} 字段 {', '.join(sorted(missing))}。请检查兼容版本。")


def check_receivers(home):
    root = pairing.data_dir(home)
    pairing.check_dingtalk(pairing.read_json(root / "personal.json"))
    pairing.check_feishu(pairing.read_json(root / "feishu.json"))


def installation_mode(dest):
    if dest.is_symlink():
        try:
            return "linked" if dest.samefile(SOURCE) else "foreign"
        except OSError:
            return "broken"
    if dest.is_dir():
        return "copy"
    return "occupied" if dest.exists() else "missing"


def show_installation(home):
    labels = {"linked": "共享软链接（当前仓库）", "foreign": "软链接指向其他位置",
              "broken": "软链接失效或不可读", "copy": "独立目录", "occupied": "安装位置被占用",
              "missing": "未安装"}
    print("桥接安装", labels[installation_mode(home / "plugins" / PLUGIN)])


def install(home, *, link=False):
    check_schema(home)
    check_receivers(home)
    dest = home / "plugins" / PLUGIN
    mode = installation_mode(dest)
    if mode in ("foreign", "broken"):
        raise SetupError("已保留其他或失效的软链接，请核实原目标后按安装 SOP 迁移。")
    if not all((SOURCE / f).is_file() for f in FILES):
        raise SetupError("仓库中的桥接文件不完整，请核对检出目录。")
    if mode == "linked":
        return "已链接到当前仓库。源码更新后请重载该 profile 的桥接。"
    if mode != "missing":
        if link:
            raise SetupError("已保留原安装。请按安装 SOP 备份并移出原目录后再执行 install --link。")
        if mode == "copy" and all((dest / f).is_file() and (dest / f).read_bytes() == (SOURCE / f).read_bytes() for f in FILES):
            return "已安装相同版本。"
        raise SetupError("目标位置已有不同版本，已保留。升级方法见 skills/hermes-im-bridge/SKILL.md。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if link:
        dest.symlink_to(SOURCE, target_is_directory=True)
        return "已链接到当前仓库。请按 SOP 启用该 profile 的桥接，已有配对可直接沿用。"
    with tempfile.TemporaryDirectory(prefix=".bridge-install-", dir=home) as tmp:
        staged = Path(tmp) / PLUGIN
        staged.mkdir()
        for f in FILES:
            shutil.copyfile(SOURCE / f, staged / f)
        staged.rename(dest)
    return "已安装桥接文件。请按 SOP 启用当前 profile 的钩子并配对。"


def dws_path(override=None):
    candidate = override or shutil.which("dws") or str(Path.home() / ".local/bin/dws")
    candidate = Path(candidate).expanduser().absolute()
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise SetupError("找不到可执行的 dws，请安装官方 DWS CLI，或提供 --dws 的完整路径。")
    return str(candidate)


def query(cli, *args):
    result = subprocess.run([cli, *args, "--format", "json"], capture_output=True, text=True,
                            env=dws_transport.user_env(), timeout=35)
    if result.returncode:
        raise SetupError("DWS 查询失败。请用网关的系统用户检查 dws auth status、组织、权限和机器人可见范围。")
    data = json.loads(result.stdout)
    if data.get("success") is False or data.get("ok") is False or data.get("error"):
        raise SetupError("DWS 拒绝了查询。请检查个人授权与应用可见范围。")
    return data


def selection(home, args):
    cli = dws_path(args.dws)
    accounts = query(cli, "profile", "list").get("profiles") or []
    if args.account:
        accounts = [a for a in accounts if a.get("profile") == args.account]
    if len(accounts) != 1:
        raise SetupError("请本地运行 dws profile list，选择自己的企业账号，用 --account 指定返回的完整 profile。")
    account = accounts[0]
    if not all(account.get(k) for k in ("profile", "corpId", "userId")):
        raise SetupError("DWS profile 缺少组织或用户信息，请重新完成本人授权。")
    scope = ["--profile", account["profile"]]
    if args.bot_id:
        bot_id = args.bot_id
    else:
        result = query(cli, "chat", "bot", "find", "--query", args.bot, "--limit", "20", *scope).get("result") or {}
        bots = [b for b in result.get("bots", []) if b.get("name") == args.bot and b.get("botOpenDingTalkId")]
        if len(bots) != 1 or result.get("hasMore"):
            raise SetupError("未找到唯一的同名机器人。请在所选账号下用 dws chat bot find 核对，再用 --bot-id 指定。")
        bot_id = bots[0]["botOpenDingTalkId"]
    info = query(cli, "chat", "+conversation-info", "--open-dingtalk-id", bot_id, *scope)
    dm = (info.get("result") or {}).get("conversationInfo") or {}
    if dm.get("singleChat") is not True or not dm.get("openConversationId"):
        raise SetupError("所选对象未返回一对一会话。请先打开正确的机器人私聊，再执行配对。")
    cid = pairing.profile_setting(home, "DINGTALK_CLIENT_ID")
    if not cid or not pairing.profile_setting(home, "DINGTALK_CLIENT_SECRET"):
        raise SetupError("当前 profile 缺少机器人应用凭据，请完成 Hermes 的 DingTalk 配置向导。")
    robot_code = args.robot_code or pairing.profile_setting(home, "DINGTALK_ROBOT_CODE") or cid
    return dict(profile=account["profile"], staff_id=account["userId"], corp_id=account["corpId"],
                chat_id=dm["openConversationId"], bot_id=bot_id, robot_code=robot_code, dws_bin=cli)


def dingtalk_mode(home, mode):
    with pairing.locked(home) as root:
        path = root / "personal.json"
        binding = pairing.read_json(path)
        if binding.get("binding_version") != 1:
            raise SetupError("请先配对钉钉私聊。")
        if mode == "robot":
            app = pairing.profile_setting(home, "DINGTALK_CLIENT_ID")
            secret = pairing.profile_setting(home, "DINGTALK_CLIENT_SECRET")
            if not app or not secret:
                raise SetupError("缺少当前机器人的应用凭据。")
            cli = dws_path(binding.get("dws_bin"))
            def call(args):
                return query(cli, "--profile", binding["profile"], *args)

            pairing.check_dingtalk(binding, migrating=True)
            prev = binding.get("dws_ingress", {})
            uid = dws_transport.owner_id(call, binding)
            if prev and (prev.get("open_id") != uid or prev.get("app_id") != app):
                raise SetupError("个人账号或机器人应用已更换，请核对配对。")
            start = int(time.time())
            probe = call(dws_transport.history_args(binding["bot_id"], start-30, start))
            if not dws_transport.complete_history(probe):
                raise SetupError("私聊历史无法完整查询，保留当前接入方式。")
            binding["dws_bin"] = cli
            binding["dws_ingress"] = {"receiver": "robot", "open_id": uid, "app_id": app,
                                      "start_sec": prev.get("start_sec", start)}
            robot_stream.config(binding, (app, secret))
            check = subprocess.run([sys.executable, "-B", robot_stream.__file__, "--check"],
                                   capture_output=True, timeout=10)
            if check.returncode:
                raise SetupError("当前 Python 缺少可用的 dingtalk-stream。请用网关的 Python 环境运行。")
        elif mode == "native":
            binding.pop("dws_ingress", None)
        else:
            raise SetupError("未知的钉钉接入方式。")
        pairing.write_private(path, binding)


def status(home):
    show_installation(home)
    root = pairing.data_dir(home)
    active = pairing.read_json(root / "personal.json")
    pending = pairing.read_json(root / "pairing.json")
    if active.get("binding_version") == 1:
        try:
            pairing.check_dingtalk(active)
            print("钉钉接入", "机器人 Stream + DWS CLI" if "dws_ingress" in active else "Hermes Stream")
        except SetupError as exc:
            print(exc)
        print("配对已完成。图片同步" + ("已开启。" if active.get("sync_images") else "已关闭。"))
        print("语音、视频和文件同步" + ("已开启。" if active.get("sync_files") else "已关闭。"))
    elif active:
        print("发现已有绑定，格式与本发行版不同。")
    elif pending.get("expires", 0) > time.time():
        print("等待 Hermes 确认。" if pending.get("sender_id") else "等待钉钉私聊确认。")
    else:
        print("尚未配对。")
    feishu = pairing.read_json(root / "feishu.json")
    if feishu:
        try:
            pairing.check_feishu(feishu)
            print("飞书接入 Lark CLI")
        except SetupError as exc:
            print(exc)
    ledger = root / "delivery.sqlite"
    if ledger.exists():
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as con:
            print("出站状态", dict(con.execute("SELECT state,COUNT(*) FROM outgoing GROUP BY state")))
            print("等待处理的入站消息", con.execute("SELECT COUNT(*) FROM deferred WHERE delivered=0").fetchone()[0])
            if active.get("dws_ingress") and con.execute("SELECT 1 FROM sqlite_master WHERE name='dws_meta'").fetchone():
                rows = con.execute("""
                    SELECT CASE WHEN o.remote_id IS NOT NULL THEN 'echo'
                                WHEN d.delivered=1 THEN 'admitted' ELSE i.state END AS stage, COUNT(*)
                    FROM dws_in i LEFT JOIN deferred d ON d.message_id=i.mid
                    LEFT JOIN outgoing o ON o.remote_id=i.mid GROUP BY stage
                """)
                print("钉钉入站", dict(rows))
                print("钉钉入站来源（累计）", dict(con.execute("SELECT source,COUNT(*) FROM dws_in GROUP BY source")))
                latest = con.execute("SELECT source FROM dws_in ORDER BY rowid DESC LIMIT 1").fetchone()
                if latest:
                    print("钉钉最近一条入站来源", latest[0])
                print("钉钉表情", dict(con.execute("SELECT reaction,COUNT(*) FROM dws_in "
                                                 "WHERE reaction IS NOT NULL GROUP BY reaction")))
                print("DWS 最近补查距今秒数", int(time.time())-con.execute("SELECT cursor FROM dws_meta").fetchone()[0])
            if feishu:
                if con.execute("SELECT 1 FROM sqlite_master WHERE name='feishu_meta'").fetchone():
                    print("飞书出站", dict(con.execute("SELECT state,COUNT(*) FROM feishu_out GROUP BY state")))
                    print("飞书入站", dict(con.execute("SELECT state,COUNT(*) FROM feishu_in GROUP BY state")))
                    if con.execute("SELECT 1 FROM sqlite_master WHERE name='feishu_thinking'").fetchone():
                        print("飞书思考表情", dict(con.execute("SELECT state,COUNT(*) FROM feishu_thinking GROUP BY state")))
                else:
                    print("飞书已配对，等待该 profile 的网关载入桥接。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True, help="目标 Hermes profile 的目录")
    parser.add_argument("--dws", help="DWS 可执行文件的路径，默认从 PATH 查找")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("doctor", "finish", "status"):
        commands.add_parser(name)
    commands.add_parser("install").add_argument("--link", action="store_true",
                                               help="将插件目录软链接到当前仓库的 bridge/，默认安装独立副本")
    commands.add_parser("dingtalk").add_argument("setting", choices=("robot", "native"))
    commands.add_parser("images").add_argument("setting", choices=("on", "off"))
    commands.add_parser("files").add_argument("setting", choices=("on", "off"))
    feishu = commands.add_parser("feishu")
    feishu.add_argument("--profile", required=True, help="已授权的飞书 lark-cli profile")
    feishu.add_argument("--use-cli", action="store_true", help="核对本人和应用后，将旧飞书绑定迁移至 Lark CLI")
    pair = commands.add_parser("pair")
    bot = pair.add_mutually_exclusive_group(required=True)
    bot.add_argument("--bot", help="钉钉机器人的准确显示名")
    bot.add_argument("--bot-id", help="机器人 botOpenDingTalkId，用于重名时")
    pair.add_argument("--account", help="DWS profile list 中的完整 profile")
    pair.add_argument("--robot-code", help="使用自定义 robotCode 的应用可指定")
    args = parser.parse_args(argv)
    home = args.home.expanduser().resolve()
    try:
        check_home(home)
        if args.command == "install":
            print(install(home, link=args.link))
        elif args.command == "doctor":
            show_installation(home)
            check_schema(home)
            check_receivers(home)
            print("Hermes 数据库具备桥接所需字段。")
            print("DWS 可执行文件", dws_path(args.dws))
            print("PDF 首页缩略图", pdf_preview.renderer() or "未找到渲染工具，PDF 仍可作为原文件打开。")
            missing = [k for k in ("DINGTALK_CLIENT_ID", "DINGTALK_CLIENT_SECRET") if not pairing.profile_setting(home, k)]
            if missing:
                raise SetupError("当前 profile 缺少 " + ", ".join(missing))
            print("机器人应用凭据已配置。两端身份将在配对时验证。")
        elif args.command == "pair":
            if not (home / "plugins" / PLUGIN / "pairing.py").is_file():
                raise SetupError("请先执行 install，并在同一 profile 启用桥接。")
            print("请在 15 分钟内，分别在目标 Hermes Bot Chat 和钉钉机器人私聊各发送一条完全相同的文字。")
            print(pairing.begin(home, selection(home, args)))
        elif args.command in ("images", "files"):
            with pairing.locked(home) as root:
                path = root / "personal.json"
                binding = pairing.read_json(path)
                if binding.get("binding_version") != 1:
                    raise SetupError("请先完成当前版本的配对。")
                flag = "sync_" + args.command
                if args.setting == "on" and not binding.get(flag):
                    with closing(pairing.source_db(home)) as src:
                        binding[args.command + "_start_seq"] = src.execute(
                            "SELECT COALESCE(MAX(seq),0) FROM session_admissions WHERE target_session_id=?",
                            (binding["session_id"],)).fetchone()[0]
                binding[flag] = args.setting == "on"
                pairing.write_private(path, binding)
            print("已保存附件同步设置，重载该 profile 的桥接后对新消息生效。")
        elif args.command == "dingtalk":
            dingtalk_mode(home, args.setting)
            print("已保存钉钉接入设置。请按安装说明第 6 步重载当前 profile，核实只有一个收件入口。")
        elif args.command == "feishu":
            from bridge.feishu_transport import enroll
            name = enroll(home, args.profile, use_cli=args.use_cli)
            print("已绑定飞书私聊", name)
            print("请用 status 核实接入方式，变更后重载此 profile 的桥接。")
        elif args.command == "finish":
            print("配对完成，新消息将开始同步。" if pairing.finish(home) else "已经完成配对。")
        else:
            status(home)
    except (SetupError, OSError, sqlite3.Error, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"操作未完成。{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

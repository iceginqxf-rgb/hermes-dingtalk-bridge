"""Optional second private IM on the same Bot Chat. Every delivery has its own receipt."""

import asyncio
import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

from . import files, images
from .feishu_reactions import ThinkingReceipts
from .feishu_transport import ApiError, Transport, message_parts, stage_parts


def stop_consumer(proc, sig=signal.SIGTERM):
    # npm distributes lark-cli with a Node launcher and a separate native consumer.
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        # On macOS a group containing only an unreaped child can report EPERM.
        if proc.poll() is None:
            proc.send_signal(sig)


def reap_consumer(proc):
    # EOF can arrive just before the launcher exits. Give it time to finish.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            proc.wait(timeout=4)
            return
        except subprocess.TimeoutExpired:
            stop_consumer(proc, sig)
    proc.wait()


def enqueue(db, key, role, kind, body, parts=()):
    entry = db.execute("INSERT OR IGNORE INTO feishu_out(local_key,role,kind,body) VALUES (?,?,?,?)",
                       (key, role, kind, body))
    if entry.rowcount:
        db.executemany("INSERT INTO feishu_media(seq,part,name,mime,data) VALUES (?,?,?,?,?)",
                       [(entry.lastrowid, i, name, mime, data) for i, (name, mime, data) in enumerate(parts)])


def put_text(db, key, role, text):
    # Stay comfortably below Feishu's post limit even for four-byte Unicode.
    for at in range(0, len(text), 3800):
        chunk = text[at:at + 3800]
        if not chunk.strip():
            continue
        if role == "bot":
            from .register import _needs_markdown
            if _needs_markdown(chunk):
                enqueue(db, f"{key}/text/{at}", role, "post", json.dumps([chunk], ensure_ascii=False))
                continue
        enqueue(db, f"{key}/text/{at}", role, "text", chunk)


class FeishuRelay:
    def __init__(self, mirror, binding, inject, plugin_id="dingtalk-bridge"):
        self.mirror = mirror
        self.binding = binding
        self.inject = inject
        self.transport = Transport(binding)
        self.stop = threading.Event()
        self.reactions = ThinkingReceipts(mirror, self.transport, plugin_id, self.stop)
        self.wake = threading.Event()
        self.reconcile = threading.Event()
        self.listener = None
        self.thread = None
        self.last_history = 0
        self.last_auth = 0
        self.lock = threading.Lock()
        self.native_ingress = binding.get("ingress") == "hermes"
        self.adapter = None
        self.restore_adapter = None
        if any(binding.get(k) != mirror.binding.get(k) for k in ("session_id", "principal")):
            raise ValueError("Feishu binding does not match Hermes session owner")
        identity = json.dumps([binding[k] for k in ("app_id", "user_id", "bot_id", "chat_id", "session_id", "principal")])
        with mirror.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS feishu_meta(id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL,
                    ding_seq INTEGER NOT NULL, history_sec INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS feishu_out(seq INTEGER PRIMARY KEY, local_key TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready',
                    first_try REAL, attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
                    remote_id TEXT UNIQUE, error TEXT);
                CREATE INDEX IF NOT EXISTS feishu_out_state ON feishu_out(state, seq);
                CREATE TABLE IF NOT EXISTS feishu_media(seq INTEGER NOT NULL, part INTEGER NOT NULL,
                    name TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY(seq, part));
                CREATE TABLE IF NOT EXISTS feishu_in(mid TEXT PRIMARY KEY, created_ms INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', retry_at REAL NOT NULL DEFAULT 0, error TEXT);
                CREATE INDEX IF NOT EXISTS feishu_in_state ON feishu_in(state,created_ms);
                CREATE TABLE IF NOT EXISTS feishu_peer(origin TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS feishu_thinking(origin TEXT NOT NULL, source_id TEXT NOT NULL,
                    mid TEXT NOT NULL UNIQUE, state TEXT NOT NULL DEFAULT 'pending', created REAL NOT NULL,
                    next_try REAL NOT NULL DEFAULT 0, reaction_id TEXT, error TEXT, PRIMARY KEY(origin, source_id));
                CREATE INDEX IF NOT EXISTS feishu_thinking_state ON feishu_thinking(state, next_try);
            """)
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM feishu_meta WHERE id=1").fetchone():
                mirror.capture(binding["session_id"], db)
            db.execute("INSERT OR IGNORE INTO feishu_meta SELECT 1,?,COALESCE(MAX(seq),0),? FROM outgoing",
                       (identity, binding["start_ms"] // 1000))
            if db.execute("SELECT identity FROM feishu_meta").fetchone()[0] != identity:
                raise ValueError("Feishu ledger belongs to another conversation")

    def project(self, db):
        """Copy newly captured Hermes payloads before the DingTalk worker can release their bytes."""
        since = db.execute("SELECT ding_seq FROM feishu_meta").fetchone()[0]
        rows = db.execute("SELECT seq,local_key,kind,body,state FROM outgoing WHERE seq>? ORDER BY seq", (since,))
        for seq, key, kind, body, state in rows:
            if state == "awaiting-correction":
                break
            if not key.startswith("feishu/in/") and state == "ready":
                role = "user" if kind == "user" else "bot"
                item = db.execute("SELECT kind,name,data FROM file_outbox WHERE seq=?", (seq,)).fetchone()
                photos = [(f"photo-{i}{images.EXTENSIONS[mime]}", mime, data) for i, mime, data in
                          db.execute("SELECT part,mime,data FROM image_outbox WHERE seq=? ORDER BY part", (seq,))]
                if item:
                    enqueue(db, key, role, item["kind"], "", [(item["name"], "", item["data"])])
                elif photos:
                    spans = json.loads(body) if kind == "bot-media" else [*range(len(photos)), body]
                    enqueue(db, key, role, "post", json.dumps(spans, ensure_ascii=False), photos)
                else:
                    put_text(db, key, role, body)
            db.execute("UPDATE feishu_meta SET ding_seq=?", (seq,))
            self.wake.set()

    def peer(self, platform, mid, text, attachments):
        """Fan a verified native user input to the other IM exactly once, before assistant output."""
        key = f"{platform}/in/{mid}"
        mirror = self.mirror
        if (platform == "dingtalk" and attachments and len(attachments) == 1
                and attachments[0].get("implicit_caption") == text):
            text = ""
        with mirror.db() as db:
            if db.execute("SELECT 1 FROM feishu_peer WHERE origin=?", (key,)).fetchone():
                return
        parts = []
        for a in attachments or ():
            path = Path(a.get("original_path") or a["path"])
            mime = a.get("mime") or ""
            kind = a.get("kind") or ("image" if mime in images.EXTENSIONS else "file")
            if kind == "file":
                kind = files.kind_of(path.name)
            data = files.snapshot(mirror.home, mirror.binding, str(path))
            parts.append((kind, files.name_of(path.name), mime, data))
        with mirror.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("INSERT OR IGNORE INTO feishu_peer VALUES (?)", (key,)).rowcount:
                return
            mirror.capture(mirror.binding["session_id"], db)
            self.project(db)
            photos = []
            for i, (kind, name, mime, data) in enumerate(parts):
                if kind == "image":
                    photos.append((name, mime, data))
                elif platform == "dingtalk":
                    enqueue(db, f"{key}/file/{i}", "user", kind, "", [(name, mime, data)])
                else:
                    files.enqueue(db, f"{key}/file/{i}", "user", kind, name, data)
            if platform == "dingtalk":
                if photos:
                    enqueue(db, key + "/images", "user", "post", json.dumps([*range(len(photos)), text[:3800]],
                            ensure_ascii=False), photos)
                put_text(db, key, "user", text[3800:] if photos else text)
            else:
                if photos:
                    mirror.queue_image_bytes(db, key, text[:4000], [(mime, data) for _, mime, data in photos])
                mirror._queue_user_text(db, key, text, first=4000 if photos else 0)
        mirror.wake.set()
        self.wake.set()

    def remember(self, mid, created, chat, sender, chat_type="p2p"):
        if (not isinstance(mid, str) or not mid.startswith("om_") or chat_type != "p2p"
                or chat != self.binding["chat_id"] or sender != self.binding["user_id"]):
            return
        try:
            created_ms = int(created)
        except (TypeError, ValueError, OverflowError):
            return
        if created_ms < self.binding["start_ms"]:
            return
        with self.mirror.db() as db:
            db.execute("INSERT OR IGNORE INTO feishu_in(mid,created_ms) VALUES (?,?)", (mid, created_ms))
        self.wake.set()
        return True

    def use_adapter(self, adapter):
        """Observe individual messages after the native bot's admission checks and before batching."""
        with self.lock:
            if not self.native_ingress or self.stop.is_set() or self.adapter is adapter:
                return
            if self.restore_adapter:
                self.restore_adapter()
                self.restore_adapter = None
            self.adapter = None
            original = getattr(adapter, "_process_inbound_message", None)
            if original is None or getattr(adapter, "_app_id", None) != self.binding["app_id"]:
                return

            async def receive(**event):
                message = event.get("message")
                user_id = getattr(event.get("sender_id"), "open_id", None)
                chat = getattr(message, "chat_id", None)
                if (not self.stop.is_set() and not event.get("is_bot") and event.get("chat_type") == "p2p"
                        and user_id == self.binding["user_id"] and chat == self.binding["chat_id"]):
                    if await asyncio.to_thread(self.remember, event.get("message_id"),
                                               getattr(message, "create_time", None), chat, user_id):
                        return
                return await original(**event)

            def restore():
                if adapter._process_inbound_message is receive:
                    adapter._process_inbound_message = original

            adapter._process_inbound_message = receive
            self.adapter = adapter
            self.restore_adapter = restore
            self.reconcile.set()
            self.wake.set()
            self.mirror.log("Feishu paired DM connected to Hermes adapter")

    def catch_up(self):
        now = int(time.time()) - 1
        with self.mirror.db() as db:
            start = db.execute("SELECT history_sec FROM feishu_meta").fetchone()[0]
        if now < start:
            return
        for row in self.transport.history(max(self.binding["start_ms"] // 1000, start - 2), now):
            if not row.get("deleted") and (row.get("sender") or {}).get("sender_type") == "user":
                self.remember(row.get("message_id"), row.get("create_time"), row.get("chat_id"), row["sender"].get("id"))
        with self.mirror.db() as db:
            db.execute("UPDATE feishu_meta SET history_sec=?", (now,))

    def accept_one(self):
        now = time.time()
        with self.mirror.db() as db:
            db.execute("UPDATE feishu_in SET state='echo',error=NULL WHERE state='pending' "
                       "AND mid IN (SELECT remote_id FROM feishu_out WHERE remote_id IS NOT NULL AND role='user')")
            # A callback can beat the sending receipt, even across a gateway restart.
            # A timed-out send cannot have created a message outside its delivery window.
            row = db.execute("SELECT i.mid FROM feishu_in i WHERE i.state='pending' AND i.retry_at<=? "
                             "AND NOT EXISTS (SELECT 1 FROM feishu_out o WHERE o.role='user' "
                             "AND o.state IN ('sending','uncertain') AND i.created_ms/1000.0 BETWEEN "
                             "o.first_try-3 AND o.first_try+3600+120) ORDER BY i.created_ms,i.rowid LIMIT 1",
                             (now,)).fetchone()
            if not row:
                return False
        mid = row["mid"]
        try:
            message = self.transport.get_message(mid)
            sender = message.get("sender") or {}
            if (message.get("chat_id") != self.binding["chat_id"] or sender.get("id") != self.binding["user_id"]
                    or sender.get("sender_type") != "user" or message.get("deleted")):
                state = "ignored"
            else:
                text, resources = message_parts(message)
                if resources:
                    active = self.mirror.binding
                    enabled = [src for src in resources if active.get("sync_images" if src["kind"] == "image" else "sync_files")]
                    if len(enabled) != len(resources):
                        text = (text + "\n〔此附件类型的桥接开关已关闭〕").strip()
                    resources = enabled
                if not text and not resources:
                    state = "unsupported"
                else:
                    try:
                        attachments = stage_parts(self.mirror, self.transport, mid, resources) if resources else []
                    except files.AttachmentTooLarge:
                        text = (text + "\n〔附件超出桥接大小或数量限制〕").strip()
                        attachments = []
                    ok = self.inject(mid, text, platform="feishu", attachments=attachments)
                    if not ok:
                        raise RuntimeError("gateway not ready")
                    state = "admitted"
            with self.mirror.db() as db:
                db.execute("UPDATE feishu_in SET state=?,error=NULL WHERE mid=?", (state, mid))
                if state == "admitted":
                    self.reactions.record(db, self.reactions.native("feishu", mid), mid)
            if state == "admitted":
                self.reactions.wake.set()
            return True
        except Exception as exc:
            with self.mirror.db() as db:
                db.execute("UPDATE feishu_in SET retry_at=?,error=? WHERE mid=?",
                           (now + 5, str(exc)[:65] if isinstance(exc, ApiError) else type(exc).__name__, mid))
            return False

    def send_one(self):
        now = time.time()
        with self.mirror.db() as db:
            row = db.execute("SELECT * FROM feishu_out WHERE state IN ('ready','sending') ORDER BY seq LIMIT 1").fetchone()
            if not row or row["retry_at"] > now:
                return False
            seq = row["seq"]
            if row["first_try"] and now - row["first_try"] >= 3500:
                db.execute("UPDATE feishu_out SET state='uncertain',error='UUID window expired' WHERE seq=?", (seq,))
                return True
            parts = db.execute("SELECT name,mime,data FROM feishu_media WHERE seq=? ORDER BY part", (seq,)).fetchall()
            db.execute("UPDATE feishu_out SET state='sending',first_try=COALESCE(first_try,?),attempts=attempts+1 WHERE seq=?",
                       (now, seq))
        try:
            receipt = self.transport.send(self.mirror.root, row, parts)
            if (receipt.get("chat_id") != self.binding["chat_id"]
                    or not str(receipt.get("message_id", "")).startswith("om_")):
                raise ValueError("missing or mismatched Feishu receipt")
            with self.mirror.db() as db:
                db.execute("UPDATE feishu_out SET state='sent',remote_id=?,body='',error=NULL WHERE seq=?",
                           (receipt["message_id"], seq))
                db.execute("DELETE FROM feishu_media WHERE seq=?", (seq,))
                if row["role"] == "user":
                    self.reactions.record(db, self.reactions.mirrored(row["local_key"]), receipt["message_id"])
            if row["role"] == "user":
                self.reactions.wake.set()
            return True
        except Exception as exc:
            # An explicit provider rejection created no bubble. Preserve its payload for repair.
            certain = isinstance(exc, ApiError) and exc.code in (230001, 230002, 230006, 230011, 230025,
                                                                  230027, 230099, 99991672, 99992402)
            error = str(exc) if isinstance(exc, ApiError) else type(exc).__name__
            with self.mirror.db() as db:
                db.execute("UPDATE feishu_out SET state=?,retry_at=?,error=? WHERE seq=?",
                           ("failed" if certain else "sending", now + min(45, 2 ** min(5, row["attempts"])), error[:80], seq))
            self.mirror.log("Feishu delivery issue " + error[:80])
            return False

    def listen(self):
        while not self.stop.is_set():
            proc = None
            try:
                with self.lock:
                    if self.stop.is_set():
                        return
                    proc = subprocess.Popen([*self.transport.command, "event", "consume", "im.message.receive_v1",
                                             "--as", "bot"], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                            env=self.transport.env, start_new_session=True)
                    self.listener = proc
                    self.reconcile.set()
                    self.wake.set()
                # An unbounded lark-cli consumer stays subscribed while stdin is open.
                with proc.stdin, proc.stdout as lines:
                    for line in lines:
                        if self.stop.is_set():
                            break
                        event = json.loads(line)
                        if event.get("sender_type") == "user":
                            self.remember(event.get("message_id"), event.get("create_time"), event.get("chat_id"),
                                          event.get("sender_id"), event.get("chat_type"))
            except (ValueError, OSError, sqlite3.Error) as exc:
                self.mirror.log("Feishu event reconnect " + type(exc).__name__)
            finally:
                if proc is not None:
                    try:
                        reap_consumer(proc)
                    finally:
                        with self.lock:
                            self.listener = None
                    if not self.stop.is_set():
                        self.mirror.log(f"Feishu event consumer exited (code {proc.returncode}); reconnecting")
            self.stop.wait(3)

    def start(self):
        self.thread = threading.Thread(target=self.run, name="bridge-feishu-delivery", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.reactions.wake.set()
        with self.lock:
            if self.restore_adapter:
                self.restore_adapter()
                self.restore_adapter = None
                self.adapter = None
            if self.listener is not None:
                self.listener.stdin.close()
                stop_consumer(self.listener)

    def run(self):
        with (self.mirror.root / "feishu-sender.lock").open("a") as lock:
            while not self.stop.is_set():
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.stop.wait(.3)
            else:
                return
            listener = None
            reactions = None
            while not self.stop.is_set():
                try:
                    now = time.monotonic()
                    if not self.last_auth or now - self.last_auth > 60:
                        self.transport.verify_account()
                        self.last_auth = now
                    if reactions is None or not reactions.is_alive():
                        reactions = threading.Thread(target=self.reactions.run, name="bridge-feishu-reactions", daemon=True)
                        reactions.start()
                    if not self.native_ingress and (listener is None or not listener.is_alive()):
                        if listener is not None:
                            self.mirror.log("Feishu event listener stopped; restarting")
                        listener = threading.Thread(target=self.listen, name="bridge-feishu-events", daemon=True)
                        listener.start()
                    # The socket delivers live messages. Scan after reconnects and periodically
                    # recover gaps, including during a steady stream of outbound messages.
                    if (not self.last_history or now - self.last_history >= 300
                            or (self.reconcile.is_set() and now - self.last_history >= 20)):
                        self.reconcile.clear()
                        self.last_history = now
                        try:
                            self.catch_up()
                        except Exception as exc:
                            self.reconcile.set()
                            self.mirror.log("Feishu history retry " + type(exc).__name__)
                    sent = self.send_one()
                    if self.accept_one() or sent:
                        continue
                except Exception as exc:
                    self.mirror.log("Feishu transport retry " + (str(exc) if isinstance(exc, ApiError) else type(exc).__name__))
                    self.stop.wait(3)
                self.wake.wait(.45)
                self.wake.clear()
            if listener is not None:
                listener.join(timeout=5)
            if reactions is not None:
                self.reactions.wake.set()
                reactions.join(timeout=12)

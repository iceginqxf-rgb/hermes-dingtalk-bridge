"""Mirror authenticated Bot Chat prompts as their owner, and match robot callbacks by message ID."""

import fcntl
import json
import sqlite3
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from . import bot_media, dws_transport, files, images
from .pairing import human_text


class PersonalMirror:
    def __init__(self, home, binding, resolve_chat, send_bot, inject, log, *, speech=None, prepare_images=None,
                 upload_bot_image=None, prepare_bot_file=None, send_bot_file=None, refresh_stream=None):
        self.home = Path(home)
        self.binding = binding
        self.resolve_chat = resolve_chat
        self.send_bot = send_bot
        self.inject = inject
        self.log = log
        self.prepare_images = prepare_images
        self.upload_bot_image = upload_bot_image
        self.prepare_bot_file = prepare_bot_file
        self.send_bot_file = send_bot_file
        self.refresh_stream = refresh_stream
        self.speech = speech
        self.feishu = None
        self.root = self.home / "plugin-data" / "dingtalk-bridge"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.dbfile = self.root / "delivery.sqlite"
        self.dbfile.touch(mode=0o600, exist_ok=True)
        self.dbfile.chmod(0o600)
        self.cli = binding.get("dws_bin") or shutil.which("dws") or str(Path.home() / ".local/bin/dws")
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.next_native_try = 0.0
        self.next_pick_cleanup = 0.0
        with self.db() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS outgoing (
                    seq INTEGER PRIMARY KEY, local_key TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
                    body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready', first_try REAL,
                    attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0,
                    task TEXT, remote_id TEXT UNIQUE, error TEXT
                );
                CREATE TABLE IF NOT EXISTS image_outbox (
                    seq INTEGER NOT NULL, part INTEGER NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
                    PRIMARY KEY(seq,part)
                );
                CREATE INDEX IF NOT EXISTS outgoing_state ON outgoing(state, seq);
                CREATE TABLE IF NOT EXISTS selected_files (
                    session TEXT NOT NULL, ref TEXT NOT NULL, name TEXT NOT NULL, data BLOB, error TEXT,
                    selected_at REAL NOT NULL, PRIMARY KEY(session,ref)
                );
                CREATE TABLE IF NOT EXISTS file_outbox (
                    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, data BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deferred (
                    message_id TEXT PRIMARY KEY, body TEXT NOT NULL, through_seq INTEGER NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0
                );
            """)
            con.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in con.execute("PRAGMA table_info(deferred)")}
            for name, sql in (("images", "TEXT"), ("retry_at", "REAL NOT NULL DEFAULT 0"), ("image_error", "TEXT")):
                if name not in columns:
                    con.execute(f"ALTER TABLE deferred ADD COLUMN {name} {sql}")
            # Existing callbacks keep the automation retry identity they may already have committed.
            if "human_submit" not in columns:
                con.execute("ALTER TABLE deferred ADD COLUMN human_submit INTEGER NOT NULL DEFAULT 0")
            con.execute("INSERT OR IGNORE INTO cursor VALUES (1,?)", (binding["start_seq"],))
            if self.speech is not None:
                self.speech.initialize(self.home, con, binding.get("start_message_id"))

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.dbfile, timeout=5)) as con, con:
            con.row_factory = sqlite3.Row
            yield con

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.run, name="dingtalk-bridge-sender", daemon=True)
            self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.feishu is not None:
            self.feishu.close()

    def owns(self, source, raw):
        staff = getattr(raw, "sender_staff_id", None) or getattr(source, "user_id_alt", None)
        sender = getattr(source, "user_id", None)
        return (getattr(source, "chat_id", None) == self.binding["chat_id"]
                and getattr(raw, "robot_code", None) == self.binding["robot_code"]
                and sender == self.binding["sender_id"]
                and (not staff or staff == self.binding["staff_id"])
                and getattr(raw, "sender_corp_id", None) in (None, "", self.binding["corp_id"]))

    def capture(self, sid, con):
        with closing(sqlite3.connect((self.home / "state.db").as_uri() + "?mode=ro", uri=True, timeout=3)) as src:
            src.execute("BEGIN")
            self._capture_prompts(sid, con, src)
            if self.speech is not None:
                self.speech.capture(self.home, sid, src, con, self._queue_bot)

    def _capture_prompts(self, sid, con, src):
        """The Desktop admission is durable before the model starts, even for a queued turn."""
        since = con.execute("SELECT seq FROM cursor WHERE id=1").fetchone()[0]
        rows = src.execute(
            "SELECT seq, admission_id, payload_json, principal_id FROM session_admissions "
            "WHERE target_session_id=? AND seq>? ORDER BY seq", (sid, since)).fetchall()
        for seq, admission, raw, principal in rows:
            if principal != self.binding["principal"]:
                continue
            payload = json.loads(raw)
            with_images = (self.binding.get("sync_images") is True
                           and seq > self.binding.get("images_start_seq", self.binding["start_seq"]))
            text = human_text(payload, with_images=with_images)
            if text is None:
                continue
            if self.binding.get("sync_files") and seq > self.binding.get("files_start_seq", self.binding["start_seq"]):
                text, picked = files.take_picks(con, sid, text)
                for i, (name, data, error) in enumerate(picked):
                    key = f"{sid}/{admission}/file/{i}"
                    if error:
                        con.execute("INSERT OR IGNORE INTO outgoing(local_key,kind,body,state,error) "
                                    "VALUES (?,'user','','media-unavailable',?)", (key,error))
                    else:
                        files.enqueue(con,key,"user",files.kind_of(name),name,data)
            if payload.get("attachments_v1"):
                if not self._queue_images(con, f"{sid}/{admission}", text[:4000], payload["attachments_v1"]):
                    continue
                first = 4000
            else:
                first = 0
            self._queue_user_text(con, f"{sid}/{admission}", text, first=first)
        if rows:
            con.execute("UPDATE cursor SET seq=? WHERE id=1", (rows[-1][0],))

    @staticmethod
    def _queue_user_text(con, key, text, *, first=0, state="ready", next_try=0):
        keys = []
        for offset in range(first, len(text), 4000):
            body = text[offset:offset + 4000]
            if body.strip():
                part_key = f"{key}/{offset}"
                entry = con.execute("INSERT OR IGNORE INTO outgoing(local_key,kind,body,state,next_try) "
                                    "VALUES (?,'user',?,?,?)", (part_key, body, state, next_try))
                if entry.rowcount:
                    keys.append(part_key)
        return keys

    def reserve_correction(self, sid, key, text):
        if self.resolve_chat()[0] != sid:
            return []
        with self.db() as con:
            con.execute("BEGIN IMMEDIATE")
            self.capture(sid, con)
            # Reserve its position before the agent can produce the next reply.
            # An interrupted process cannot prove acceptance. Let later traffic
            # proceed once the reservation expires, retaining its evidence.
            return self._queue_user_text(con, key, text, state="awaiting-correction", next_try=time.time() + 60)

    def finish_correction(self, keys, accepted):
        if not keys:
            return
        pending = " WHERE local_key=? AND state IN ('awaiting-correction','correction-unknown')"
        with self.db() as con:
            if accepted is False:
                con.executemany("DELETE FROM outgoing" + pending, [(key,) for key in keys])
            else:
                state = "ready" if accepted else "correction-unknown"
                con.executemany("UPDATE outgoing SET state=?,next_try=0" + pending, [(state, key) for key in keys])
        self.wake.set()

    def _queue_images(self, con, key, caption, attachment):
        try:
            parts = images.read_outgoing(self.home, attachment)
        except Exception as exc:
            # Preserve evidence for this admission without losing future messages to a bad file.
            con.execute("INSERT OR IGNORE INTO outgoing(local_key,kind,body,state,error) "
                        "VALUES (?,'user',?,'media-unavailable',?)", (key + "/images/0", caption, type(exc).__name__))
            self.log("personal: admitted images could not be captured")
            return False
        self.queue_image_bytes(con, key, caption, parts)
        return True

    @staticmethod
    def queue_image_bytes(con, key, caption, parts):
        for start in range(0, len(parts), images.DWS_IMAGE_BATCH):
            entry = con.execute("INSERT OR IGNORE INTO outgoing(local_key,kind,body) VALUES (?,'user',?)",
                                (f"{key}/images/{start}", caption if start == 0 else ""))
            if entry.rowcount:
                con.executemany("INSERT INTO image_outbox VALUES (?,?,?,?)",
                                [(entry.lastrowid, n, mime, data) for n, (mime, data) in
                                 enumerate(parts[start:start + images.DWS_IMAGE_BATCH])])

    def _queue_bot(self, con, key, text):
        if self.binding.get("sync_files") and "media:" in text.lower():
            if con.execute("SELECT 1 FROM outgoing WHERE local_key=?", (key,)).fetchone():
                return
            force_document = "[[as_document]]" in text
            text = text.replace("[[audio_as_voice]]", "").replace("[[as_document]]", "")
            spans = bot_media.file_spans(self.home, text)
            if spans:
                self._queue_file_reply(con, key, text, spans, force_document)
                return
        self._queue_bot_text(con, key, text)

    def _queue_file_reply(self, con, key, text, spans, force_document):
        keys = (key if i == 0 else f"{key}/part/{i}" for i in range(len(spans) * 2 + 1))
        offset = 0
        seen = set()
        for start, end, raw in spans:
            caption = text[offset:start].strip()
            if caption:
                self._queue_bot_text(con, next(keys), caption)
            offset = end
            if raw in seen:
                continue
            seen.add(raw)
            try:
                data = files.snapshot(self.home, self.binding, raw)
            except (OSError, ValueError):
                self._queue_bot_text(con, next(keys), "〔附件不可用或超出大小限制〕")
                continue
            name = files.name_of(raw)
            kind = "file" if force_document else files.kind_of(name)
            files.enqueue(con, next(keys), "bot-attachment", kind, name, data)
        if tail := text[offset:].strip():
            self._queue_bot_text(con, next(keys), tail)

    def _queue_bot_text(self, con, key, text):
        entry = con.execute("INSERT OR IGNORE INTO outgoing(local_key,kind,body) VALUES (?,'bot',?)", (key, text))
        if not entry.rowcount or "media:" not in text.lower():
            return
        chunks, parts = bot_media.capture(self.home, self.binding, text)
        if parts:
            con.executemany("INSERT INTO image_outbox VALUES (?,?,?,?)",
                            [(entry.lastrowid, i, mime, data) for i, (mime, data) in enumerate(parts)])
            con.execute("UPDATE outgoing SET kind='bot-media',body=? WHERE seq=?",
                        (json.dumps(chunks, ensure_ascii=False), entry.lastrowid))
        elif chunks != [text]:
            con.execute("UPDATE outgoing SET body=? WHERE seq=?", ("".join(chunks), entry.lastrowid))

    def queue_reply(self, sid, turn, text):
        if not text or not text.strip() or not turn:
            return
        with self.db() as con:
            con.execute("BEGIN IMMEDIATE")
            self.capture(sid, con)
            self._queue_bot(con, f"{sid}/reply/{turn}", text)
        self.wake.set()

    def callback(self, message_id, text, sources=None):
        """Wait for receipts when a callback beats DWS. Equal text alone never consumes a DM."""
        if not message_id:
            return None
        with self.db() as con:
            con.execute("BEGIN IMMEDIATE")
            status = self.enqueue_callback(con, message_id, text, sources)
        self.wake.set()
        return status

    def enqueue_callback(self, con, message_id, text, sources):
        """Caller owns one transaction for the inbox ID and the receipt gate."""
        if con.execute("SELECT 1 FROM outgoing WHERE remote_id=?", (message_id,)).fetchone():
            return "personal-mirror-confirmed"
        previous = con.execute("SELECT delivered FROM deferred WHERE message_id=?", (message_id,)).fetchone()
        if previous:
            return "personal-native-seen" if previous[0] else "personal-callback-queued"
        pending = con.execute(
            "SELECT MAX(seq) FROM outgoing WHERE kind='user' AND "
            "(state IN ('sending','checking') OR (state='hold' AND "
            "(trim(body)=? OR (? AND (EXISTS(SELECT 1 FROM image_outbox i WHERE i.seq=outgoing.seq) "
            "OR EXISTS(SELECT 1 FROM file_outbox f WHERE f.seq=outgoing.seq))))))",
            (text.strip(), bool(sources))).fetchone()[0]
        con.execute("INSERT INTO deferred(message_id,body,through_seq,human_submit,images) VALUES (?,?,?,1,?)",
                    (message_id, text, pending or 0, json.dumps(sources) if sources else None))
        return "personal-mirror-awaiting-receipt" if pending else "personal-native-queued"

    def settle_callbacks(self):
        if time.monotonic() < self.next_native_try:
            return
        with self.db() as con:
            con.execute("DELETE FROM deferred WHERE message_id IN "
                        "(SELECT remote_id FROM outgoing WHERE remote_id IS NOT NULL)")
            rows = con.execute("SELECT message_id,body,human_submit,images FROM deferred AS d WHERE delivered=0 AND retry_at<=? AND NOT EXISTS "
                               "(SELECT 1 FROM outgoing o WHERE o.kind='user' AND o.seq<=d.through_seq "
                               "AND (o.state IN ('sending','checking') OR (o.state='hold' AND (trim(o.body)=trim(d.body) OR "
                               "(d.images IS NOT NULL AND (EXISTS(SELECT 1 FROM image_outbox i WHERE i.seq=o.seq) "
                               "OR EXISTS(SELECT 1 FROM file_outbox f WHERE f.seq=o.seq))))))) "
                               "ORDER BY d.rowid", (time.time(),)).fetchall()
        for msg_id, body, human_submit, raw_images in rows:
            try:
                if raw_images:
                    attachments = self.prepare_images(msg_id, json.loads(raw_images))
                    admitted = self.inject(msg_id, body, attachments=attachments)
                else:
                    admitted = self.inject(msg_id, body) if human_submit else self.inject(msg_id, body, legacy=True)
            except files.AttachmentTooLarge:
                with self.db() as con:
                    con.execute("UPDATE deferred SET images=NULL, body=?, image_error='over-size-limit' WHERE message_id=?",
                                (body.rstrip() + "\n〔附件超过 20 MiB，无法同步〕", msg_id))
                self.wake.set()
                return
            except Exception as exc:
                self.log(f"personal: native admission deferred ({type(exc).__name__})")
                if raw_images:
                    with self.db() as con:
                        con.execute("UPDATE deferred SET retry_at=?,image_error=? WHERE message_id=?",
                                    (time.time() + 15, type(exc).__name__, msg_id))
                    continue
                admitted = False
            if not admitted:
                # Retry the exact same gateway request ID. Outbound work remains independent.
                self.next_native_try = time.monotonic() + 5
                break
            with self.db() as con:
                con.execute("UPDATE deferred SET delivered=1,body='',images=NULL,image_error=NULL WHERE message_id=?", (msg_id,))
            self.log("personal: distinct DingTalk message admitted")

    def dws(self, args, body=None, *, cwd=None):
        cmd = [self.cli, *args, "--profile", self.binding["profile"], "--format", "json",
               "--timeout", "60" if cwd else "12"]
        result = subprocess.run(cmd, input=body, cwd=cwd, capture_output=True, text=True,
                                env=dws_transport.user_env(), timeout=100 if cwd else 22)
        if result.returncode:
            reason = "dws-exit-" + str(result.returncode)
            for data in (result.stderr, result.stdout):
                try:
                    reason = str(json.loads(data)["error"]["reason"])
                    break
                except (ValueError, KeyError, TypeError):
                    continue
            raise RuntimeError(reason[:110])
        return json.loads(result.stdout)

    def deliver(self, row):
        seq = row["seq"]
        if row["kind"] in ("bot", "bot-media", "bot-attachment"):
            body = row["body"]
            prepared = None
            if row["kind"] != "bot":
                try:
                    with self.db() as con:
                        if row["kind"] == "bot-attachment":
                            part = con.execute("SELECT kind,name,data FROM file_outbox WHERE seq=?", (seq,)).fetchone()
                        else:
                            parts = con.execute("SELECT mime,data FROM image_outbox WHERE seq=? ORDER BY part", (seq,)).fetchall()
                    if row["kind"] == "bot-attachment":
                        prepared = self.prepare_bot_file(part)
                    else:
                        sources = [self.upload_bot_image(mime, data) for mime, data in parts]
                        body = bot_media.render(json.loads(body), sources)
                except Exception as exc:
                    # An upload cannot create a chat message. Retry it before entering bot-in-flight.
                    attempt = row["attempts"] + 1
                    with self.db() as con:
                        con.execute("UPDATE outgoing SET state=?,attempts=?,next_try=?,error=? WHERE seq=?",
                                    ("ready" if attempt < 4 else "media-unavailable", attempt,
                                     time.time() + 2 ** attempt, type(exc).__name__, seq))
                    self.log(f"personal: robot media upload seq={seq} attempt={attempt} ({type(exc).__name__})")
                    return
            # batchSend has no personal idempotency key. Never blindly replay an ambiguous robot post.
            with self.db() as con:
                con.execute("UPDATE outgoing SET state='bot-in-flight' WHERE seq=?", (seq,))
            ok = self.send_bot_file(*prepared) if prepared else self.send_bot(body)
            with self.db() as con:
                con.execute("UPDATE outgoing SET state=?,body=CASE WHEN ? THEN '' ELSE body END,error=NULL WHERE seq=?",
                            ("sent" if ok else "bot-unknown", bool(ok), seq))
                if ok and row["kind"] != "bot":
                    con.execute("DELETE FROM image_outbox WHERE seq=?", (seq,))
                    con.execute("DELETE FROM file_outbox WHERE seq=?", (seq,))
            self.log(f"personal: robot reply seq={seq} {'delivered' if ok else 'unconfirmed'}")
            return

        now = time.time()
        if not row["task"] and row["first_try"] and now-row["first_try"] >= 23*3600:
            with self.db() as con:
                con.execute("UPDATE outgoing SET state='hold',error='idempotency window expired' WHERE seq=?", (seq,))
            self.log(f"personal: seq={seq} requires reconciliation; old user send not repeated")
            return
        with self.db() as con:
            con.execute("UPDATE outgoing SET state=?,first_try=COALESCE(first_try,?),attempts=attempts+1 "
                        "WHERE seq=?", ("checking" if row["task"] else "sending", now, seq))
        op = str(uuid.uuid5(uuid.NAMESPACE_URL, "hermes-dingtalk/" + row["local_key"]))
        try:
            if not row["task"]:
                args = ["chat", "+messages-send", "--as", "user", "--open-dingtalk-id",
                        self.binding["bot_id"], "--idempotency-key", op]
                with self.db() as con:
                    parts = con.execute("SELECT mime,data FROM image_outbox WHERE seq=? ORDER BY part", (seq,)).fetchall()
                    file = con.execute("SELECT kind,name,data FROM file_outbox WHERE seq=?", (seq,)).fetchone()
                if file:
                    acknowledgement = files.send_user(self.dws, self.root, args, file)
                elif parts:
                    acknowledgement = images.send_outgoing(self.dws, self.root, args, row["body"], parts)
                else:
                    acknowledgement = self.dws([*args, "--text", "-", "--body-stdin", "--yes"], row["body"])
                task = (acknowledgement.get("sendReceipt") or {}).get("openTaskId")
                if not acknowledgement.get("ok") or not task:
                    raise ValueError("personal send returned no task ID")
                with self.db() as con:
                    con.execute("UPDATE outgoing SET task=?,state='checking',next_try=0 WHERE seq=?", (task, seq))
            else:
                task = row["task"]
            result = self.dws(["chat", "message", "query-send-status", "--open-task-id", task])
            detail = result.get("result") or {}
            if str(detail.get("sendStatus", "")).upper() in ("FAILED", "FAIL", "CANCELLED", "CANCELED"):
                with self.db() as con:
                    con.execute("UPDATE outgoing SET state='failed',error='DingTalk rejected the send' WHERE seq=?", (seq,))
                self.log(f"personal: DingTalk rejected user seq={seq}")
                return
            ref = result.get("messageRef") or detail
            if ref.get("openConversationId") and ref["openConversationId"] != self.binding["chat_id"]:
                with self.db() as con:
                    con.execute("UPDATE outgoing SET state='hold',error='unexpected receipt conversation' WHERE seq=?", (seq,))
                self.log(f"personal: wrong receipt conversation seq={seq}; inspect binding")
                return
            if not result.get("readyForMessageActions") or not ref.get("openMessageId") or ref.get("openConversationId") != self.binding["chat_id"]:
                raise ValueError("waiting for confirmed message ID")
            with self.db() as con:
                con.execute("UPDATE outgoing SET state='sent',remote_id=?,body='',error=NULL WHERE seq=?",
                            (ref["openMessageId"], seq))
                con.execute("DELETE FROM image_outbox WHERE seq=?", (seq,))
                con.execute("DELETE FROM file_outbox WHERE seq=?", (seq,))
                consumed = con.execute("DELETE FROM deferred WHERE message_id=?", (ref["openMessageId"],)).rowcount
            self.log(f"personal: confirmed user seq={seq} early_echo={consumed}")
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
            # A known task is polled, never submitted again. A lost task response retries with
            # exactly the same official idempotency key while its documented window is open.
            reason = str(exc)[:110] if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__
            with self.db() as con:
                con.execute("UPDATE outgoing SET next_try=?,error=? WHERE seq=?",
                            (time.time() + min(60, 2**min(6, row["attempts"])), reason, seq))
            self.log(f"personal: seq={seq} waiting for delivery: {reason}")

    def tick(self):
        if self.refresh_stream is not None:
            self.refresh_stream()
        sid, _ = self.resolve_chat()
        if not sid:
            return False
        with self.db() as con:
            con.execute("BEGIN IMMEDIATE")
            if time.monotonic() >= self.next_pick_cleanup:
                con.execute("DELETE FROM selected_files WHERE selected_at<?", (time.time() - 7 * 86400,))
                self.next_pick_cleanup = time.monotonic() + 3600
            con.execute("UPDATE outgoing SET state='correction-unknown',next_try=0 "
                        "WHERE state='awaiting-correction' AND next_try<=?", (time.time(),))
            self.capture(sid, con)
        self.settle_callbacks()
        with self.db() as con:
            if self.feishu is not None:
                con.execute("BEGIN IMMEDIATE")
                self.feishu.project(con)
            row = con.execute("SELECT * FROM outgoing WHERE state IN ('ready','sending','checking','awaiting-correction') "
                              "ORDER BY seq LIMIT 1").fetchone()
        if row and row["state"] != "awaiting-correction" and row["next_try"] <= time.time():
            self.deliver(row)
            return True
        return False

    def run(self):
        # During a hot reload the old thread can still be finishing one HTTPS operation.
        # The file lock serializes transport calls across both plugin instances and processes.
        with (self.root / "sender.lock").open("a") as f:
            while not self.stop.is_set():
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.stop.wait(.4)
            else:
                return
            self.log("personal: sender ready")
            while not self.stop.is_set():
                try:
                    if self.tick():
                        continue
                except Exception as exc:
                    self.log(f"personal: sender retry ({type(exc).__name__})")
                self.wake.wait(.65)
                self.wake.clear()

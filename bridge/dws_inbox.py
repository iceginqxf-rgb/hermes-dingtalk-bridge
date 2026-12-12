"""DWS live event hints + bounded reconciliation for one already-paired robot DM."""

import fcntl
import json
import subprocess
import threading
import time

from . import dws_transport as wire
from .files import name_of


class DwsInbox:
    def __init__(self, mirror, robot):
        self.mirror, self.robot = mirror, robot
        self.binding = mirror.binding
        settings = self.binding["dws_ingress"]
        self.owner = settings["open_id"]
        self.since = int(settings["start_sec"])
        if not self.owner or self.owner == self.binding["bot_id"] or self.since <= 0:
            raise ValueError("invalid DWS enrollment")
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.rescan = threading.Event()
        self.online = threading.Event()
        self.react = threading.Event()
        self.lock = threading.Lock()
        self.consumer = None
        with mirror.db() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS dws_in(
                    mid TEXT PRIMARY KEY, source TEXT NOT NULL, received REAL NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    retry_at REAL NOT NULL DEFAULT 0, reaction TEXT, error TEXT
                );
                CREATE INDEX IF NOT EXISTS dws_pending ON dws_in(state,retry_at);
                CREATE TABLE IF NOT EXISTS dws_meta(
                    id INTEGER PRIMARY KEY CHECK(id=1), cursor INTEGER NOT NULL
                );
            """)
            con.execute("INSERT OR IGNORE INTO dws_meta VALUES (1,?)", (self.since,))

    def _record(self, con, mid, chat, sender, source):
        if (chat != self.binding["chat_id"] or sender != self.owner or
                not isinstance(mid, str) or not mid.strip() or mid.startswith("-") or
                len(mid) > 256 or "," in mid or mid == self.binding.get("pair_message_id")):
            return False
        return bool(con.execute("INSERT OR IGNORE INTO dws_in(mid,source,received) VALUES (?,?,?)",
                                (mid, source, time.time())).rowcount)

    def event(self, hint):
        with self.mirror.db() as con:
            new = self._record(con, hint.get("message_id"), hint.get("conversation_id"),
                               hint.get("sender_open_dingtalk_id"), "event")
        if new:
            self.wake.set()
        return new

    def catch_up(self):
        with self.mirror.db() as con:
            cursor = con.execute("SELECT cursor FROM dws_meta").fetchone()[0]
        start = max(self.since, cursor - 5)
        now = int(time.time())
        end = min(now, start + 21600)
        while end > start:
            data = self.mirror.dws(wire.history_args(self.binding["bot_id"], start, end))
            if (data.get("complete") is True and isinstance(data.get("messages"), list)
                    and not any(data.get(k) for k in ("partial", "hasMore", "failedCount", "truncated"))):
                break
            if end - start <= 10:
                raise ValueError("incomplete DWS history")
            end = (end + start) // 2
        else:
            return False
        if self.stop.is_set():
            return False
        with self.mirror.db() as con:
            for row in data["messages"]:
                self._record(con, row.get("messageId"), row.get("conversationId"), row.get("senderId"), "history")
            con.execute("UPDATE dws_meta SET cursor=max(cursor,?)", (end,))
        self.wake.set()
        return end < now

    def _accept(self, mid):
        # Treat event payloads only as hints. Re-check the authoritative sender, DM,
        # time and resource manifest even if the event came from the shared local bus.
        data = self.mirror.dws(["chat", "message", "list-by-ids", "--msg-ids", mid])
        matches = [m for m in (data.get("result") or {}).get("messages", [])
                   if (m.get("openMessageId") or m.get("messageId")) == mid]
        if len(matches) != 1 or data.get("decryptFailedCount"):
            raise ValueError("DWS message unavailable")
        msg = matches[0]
        stamp = wire.created_sec(msg.get("createTime"))
        if (msg.get("openConversationId") != self.binding["chat_id"]
                or msg.get("senderOpenDingTalkId") != self.owner or stamp < self.since):
            return "ignored", False
        text, sources = wire.parts(msg)
        sources = [s for s in sources if self.binding.get(
            "sync_images" if s["kind"] == "image" else "sync_files")]
        for src in sources:
            src["name"] = name_of(src["name"])
        if not (text.strip() or sources):
            return "ignored", False
        if self.stop.is_set():
            raise InterruptedError
        status = self.mirror.callback(mid, text, sources)
        if not status:
            raise ValueError("unrecognized DWS callback")
        state = "echo" if status == "personal-mirror-confirmed" else "queued"
        return state, time.time() - stamp < 120

    def step(self):
        with self.mirror.db() as con:
            row = con.execute("SELECT mid,attempts FROM dws_in WHERE state='pending' AND retry_at<=? "
                              "ORDER BY rowid LIMIT 1", (time.time(),)).fetchone()
        if not row:
            return False
        mid, attempts = row
        try:
            state, react = self._accept(mid)
        except Exception as exc:
            with self.mirror.db() as con:
                con.execute("UPDATE dws_in SET retry_at=?,attempts=attempts+1,error=? WHERE mid=?",
                            (time.time() + min(300, 2 ** min(attempts, 9)), type(exc).__name__, mid))
            if attempts in (0, 4, 10):
                self.mirror.log("DWS message deferred " + type(exc).__name__)
            return True
        with self.mirror.db() as con:
            con.execute("UPDATE dws_in SET state=?,reaction=?,error=NULL WHERE mid=?",
                        (state, "pending" if react else None, mid))
        if react:
            self.react.set()
        return True

    def reactions(self):
        # Robot requests must not hold up user admissions or trigger a second turn.
        while not self.stop.is_set():
            try:
                with self.mirror.db() as con:
                    con.execute("BEGIN IMMEDIATE")
                    con.execute("UPDATE dws_in SET reaction='expired' WHERE reaction='pending' AND received<?",
                                (time.time()-120,))
                    row = con.execute("SELECT mid FROM dws_in WHERE reaction='pending' ORDER BY rowid LIMIT 1").fetchone()
                    if row:
                        con.execute("UPDATE dws_in SET reaction='claimed' WHERE mid=?", (row[0],))
                if row:
                    try:
                        ok = self.robot.thinking(self.binding["robot_code"], self.binding["chat_id"], row[0])
                    except Exception:
                        ok = False
                    with self.mirror.db() as con:
                        con.execute("UPDATE dws_in SET reaction=? WHERE mid=?", ("sent" if ok else "failed", row[0]))
                    continue
            except Exception as exc:
                self.mirror.log("DWS reaction worker retry " + type(exc).__name__)
            if not self.stop.is_set():
                self.react.wait(30)
            self.react.clear()

    def _ready(self, proc):
        for line in proc.stderr:
            if "[event] ready" in line:
                self.online.set()
                self.mirror.log("DWS paired consumer ready")

    def listen(self):
        delay = 1
        while not self.stop.is_set():
            try:
                with self.lock:
                    if self.stop.is_set():
                        return
                    proc = self.consumer = subprocess.Popen(
                        wire.subscribe(self.mirror.cli, self.binding), env=wire.user_env(), stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace", bufsize=1)
                with proc:
                    log = threading.Thread(target=self._ready, args=(proc,), daemon=True)
                    log.start()
                    try:
                        for line in proc.stdout:
                            if self.stop.is_set():
                                break
                            try:
                                hint = json.loads(line)
                                if isinstance(hint, dict):
                                    self.event(hint)
                            except ValueError:
                                self.rescan.set()
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
                        log.join(timeout=2)
            except Exception as exc:
                self.mirror.log("DWS listener retry " + type(exc).__name__)
            finally:
                with self.lock:
                    self.consumer = None
                if self.online.is_set():
                    delay = 1
                self.online.clear()
                self.rescan.set()
            self.stop.wait(delay)
            delay = min(delay * 2, 60)

    def reconcile(self):
        while not self.stop.is_set():
            self.rescan.clear()
            try:
                more = self.catch_up()
                delay = 1 if more else (60 if self.online.is_set() else 15)
            except Exception as exc:
                self.mirror.log("DWS history retry " + type(exc).__name__)
                delay = 15
            if not self.stop.is_set():
                self.rescan.wait(delay)

    def start(self):
        threading.Thread(target=self.run, name="dws-inbox", daemon=True).start()

    def close(self):
        self.stop.set()
        self.react.set()
        self.wake.set()
        self.rescan.set()
        with self.lock:
            if self.consumer is not None and self.consumer.poll() is None:
                self.consumer.terminate()

    def run(self):
        with (self.mirror.root / "dws-inbox.lock").open("a") as lock:
            while not self.stop.is_set():
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if wire.owner_id(self.mirror.dws, self.binding) != self.owner:
                        raise ValueError("DWS account changed")
                    break
                except BlockingIOError:
                    self.stop.wait(.3)
                except Exception as exc:
                    self.mirror.log("DWS enrollment retry " + type(exc).__name__)
                    self.stop.wait(15)
            else:
                return
            workers = [threading.Thread(target=fn, name="dws-" + fn.__name__, daemon=True)
                       for fn in (self.listen, self.reconcile, self.reactions)]
            for worker in workers:
                worker.start()
            while not self.stop.is_set():
                try:
                    if self.step():
                        continue
                except Exception as exc:
                    self.mirror.log("DWS inbox retry " + type(exc).__name__)
                self.wake.wait(1)
                self.wake.clear()
            for worker in workers:
                worker.join()

"""A Feishu bot reaction acknowledges the start of one paired human input."""

import re
import sqlite3
import threading
import time
from contextlib import closing

from . import pairing
from .feishu_transport import ApiError


class ThinkingReceipts:
    def __init__(self, mirror, transport, plugin_id, stop):
        self.mirror = mirror
        self.transport = transport
        self.plugin_id = plugin_id
        self.stop = stop
        self.wake = threading.Event()

    def native(self, platform, mid):
        session_key = self.mirror.binding.get("session_key")
        if session_key:
            return "request", pairing.native_request_id(self.plugin_id, session_key, platform, mid)
        return None

    def mirrored(self, key):
        # DingTalk message IDs are opaque and may contain slashes.
        ding = re.fullmatch(r"dingtalk/in/(.+)/(?:images|(?:file|text)/[0-9]+)", key)
        if ding:
            return self.native("dingtalk", ding[1])
        sid, sep, rest = key.partition("/")
        if not sep or sid != self.mirror.binding["session_id"]:
            return None
        origin, sep, part = rest.partition("/")
        if origin == "correction" and sep:
            # These parts can be sent only after the active turn accepts the redirect.
            return "redirect", part.split("/", 1)[0]
        if origin and sep:
            return "admission", origin
        return None

    def record(self, db, source, mid):
        if source:
            db.execute("INSERT OR IGNORE INTO feishu_thinking(origin,source_id,mid,created) VALUES (?,?,?,?)",
                       (*source, mid, time.time()))

    def readiness(self, row):
        if row["origin"] == "redirect":
            return "started"
        column = "request_id" if row["origin"] == "request" else "admission_id"
        binding = self.mirror.binding
        with closing(pairing.source_db(self.mirror.home)) as src:
            admission = src.execute(
                f"SELECT status,outcome FROM session_admissions WHERE {column}=? AND target_session_id=? "
                "AND principal_id=?", (row["source_id"], binding["session_id"], binding["principal"])).fetchone()
        if not admission:
            # A peer message may reach Feishu before the gateway commits its admission.
            return "skipped" if time.time() - row["created"] > 86400 else "pending"
        status, outcome = admission
        if status == "started" or (status == "terminal" and outcome == "completed"):
            return "started"
        return "pending" if status == "queued" else "skipped"

    def step(self):
        with self.mirror.db() as db:
            row = db.execute("SELECT * FROM feishu_thinking WHERE state='pending' AND next_try<=? "
                             "ORDER BY next_try,rowid LIMIT 1", (time.time(),)).fetchone()
        if not row:
            return False
        mid = row["mid"]
        state = self.readiness(row)
        with self.mirror.db() as db:
            if state != "started":
                db.execute("UPDATE feishu_thinking SET state=?,next_try=? WHERE mid=? AND state='pending'",
                           (state, time.time() + 1, mid))
                return True
            claimed = db.execute("UPDATE feishu_thinking SET state='sending' WHERE mid=? AND state='pending'", (mid,))
            if not claimed.rowcount:
                return True
        try:
            receipt = self.transport.thinking(mid)
            if (not receipt.get("reaction_id") or (receipt.get("operator") or {}).get("operator_type") != "app"
                    or (receipt.get("reaction_type") or {}).get("emoji_type") != "THINKING"):
                raise ValueError("unexpected Feishu reaction receipt")
        except Exception as exc:
            error = str(exc)[:80] if isinstance(exc, ApiError) else type(exc).__name__
            with self.mirror.db() as db:
                db.execute("UPDATE feishu_thinking SET state='unconfirmed',error=? WHERE mid=?", (error, mid))
            self.mirror.log("Feishu thinking receipt unconfirmed " + error)
            return True
        with self.mirror.db() as db:
            db.execute("UPDATE feishu_thinking SET state='sent',reaction_id=? WHERE mid=?", (receipt["reaction_id"], mid))
        return True

    def run(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if self.step():
                    continue
                with self.mirror.db() as db:
                    due = db.execute("SELECT MIN(next_try) FROM feishu_thinking WHERE state='pending'").fetchone()[0]
                self.wake.wait(max(0, due - time.time()) if due is not None else 60)
            except (sqlite3.Error, OSError) as exc:
                self.mirror.log("Feishu reaction worker retry " + type(exc).__name__)
                self.stop.wait(2)

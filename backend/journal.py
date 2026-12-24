"""Append-only, hash-chained journal.

Nothing is ever updated in place. A step's current status is worked out by
replaying events, and each event's hash covers the one before it, so editing
history afterwards is detectable.
"""
import hashlib
import json
import sqlite3
import time

GENESIS = "0" * 64


def _digest(prev, ts, kind, payload):
    return hashlib.sha256(f"{prev}|{ts}|{kind}|{payload}".encode()).hexdigest()


class Journal:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,"
            " ts REAL, kind TEXT, payload TEXT, prev_hash TEXT, hash TEXT)"
        )
        self.runs, self.steps, self.rules = {}, {}, {}
        for kind, payload, ts in self.conn.execute("SELECT kind,payload,ts FROM events ORDER BY seq").fetchall():
            self._fold(kind, json.loads(payload), ts)

    def append(self, kind, payload):
        ts = time.time()
        last = self.conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        prev = last[0] if last else GENESIS
        body = json.dumps(payload, sort_keys=True)
        self.conn.execute(
            "INSERT INTO events(ts,kind,payload,prev_hash,hash) VALUES(?,?,?,?,?)",
            (ts, kind, body, prev, _digest(prev, ts, kind, body)),
        )
        self._fold(kind, json.loads(body), ts)

    def _fold(self, kind, p, ts):
        if kind == "run":
            self.runs[p["id"]] = {**p, "ts": ts, "status": "running", "summary": ""}
        elif kind == "run_end":
            self.runs[p["id"]].update(status=p["status"], summary=p["summary"])
        elif kind in ("intent", "held", "read"):
            status = {"intent": "intent", "held": "held", "read": "read"}[kind]
            old = self.steps.get(p["id"], {})
            self.steps[p["id"]] = {**old, **p, "ts": old.get("ts", ts), "status": status}
        elif kind == "commit":
            step = self.steps[p["id"]]
            step["status"] = "committed"
            for sid in step.get("undoes", []):
                self.steps[sid].update(status="undone", undone_by=step["id"])
            for sid in step.get("withdraws", []):
                self.steps[sid].update(status="withdrawn", undone_by=step["id"])
            for sid in step.get("redoes", []):
                self.steps[sid].update(status="committed", undone_by=None)
            for sid in step.get("reholds", []):
                self.steps[sid].update(status="held", undone_by=None)
        elif kind in ("abort", "rejected", "in_doubt"):
            self.steps[p["id"]].update(
                status={"abort": "aborted"}.get(kind, kind), error=p.get("error", ""))
        elif kind == "rule":
            self.rules[p["id"]] = {**self.rules.get(p["id"], {}), **p}

    def ordered(self):
        return sorted(self.steps.values(), key=lambda s: s["id"])

    def next_step_id(self):
        return max(self.steps, default=0) + 1

    def verify(self):
        """Recompute the whole chain. Returns (ok, events checked, first bad seq)."""
        prev, count = GENESIS, 0
        for seq, ts, kind, body, prev_hash, digest in self.conn.execute(
            "SELECT seq,ts,kind,payload,prev_hash,hash FROM events ORDER BY seq"
        ):
            if prev_hash != prev or digest != _digest(prev, ts, kind, body):
                return False, count, seq
            prev, count = digest, count + 1
        return True, count, None

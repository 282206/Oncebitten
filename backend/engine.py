"""The core: run steps through the journal, and take them back.

Write path:  plan -> check rules -> journal the intent -> apply -> journal the commit
Undo path:   find what depends on the step -> rehearse in a transaction that is
             rolled back -> run the same thing for real as a new journaled step
"""
import os
import threading
import uuid

from . import guards, tools
from . import world as w
from .journal import Journal

ACTIVE = ("committed", "held")


class Busy(Exception):
    pass


class Engine:
    def __init__(self, folder):
        self.lock = threading.RLock()
        self.running = False
        path = os.path.join(folder, "world.db")
        fresh = not os.path.exists(path)
        self.world = w.connect(path)
        if fresh:
            w.seed(self.world)
        self.journal = Journal(os.path.join(folder, "journal.db"))
        self.crash_at = None  # tests set this to stop at a chosen point
        self.recover()

    # --- running steps -----------------------------------------------------
    def start_run(self, goal, mode):
        with self.lock:
            if self.running:
                raise Busy("The agent is still working")
            self.running = True
            rid = uuid.uuid4().hex[:8]
            self.journal.append("run", {"id": rid, "goal": goal, "mode": mode})
            return rid

    def end_run(self, rid, status, summary):
        with self.lock:
            self.journal.append("run_end", {"id": rid, "status": status, "summary": summary})
            self.running = False

    def call(self, rid, tool, args, why=""):
        """Run one tool call for the agent. Returns what the agent gets to see."""
        with self.lock:
            sid = self.journal.next_step_id()
            base = {"id": sid, "run": rid, "actor": "agent", "tool": tool, "args": args, "why": why}
            try:
                if tool in tools.READS:
                    result = tools.READS[tool](self.world, **args)
                    self.journal.append("read", {**base, "title": f"Look up {tool.split('_', 1)[1]}", "found": len(result)})
                    return {"status": "ok", "result": result}
                if tool not in tools.WRITES:
                    return {"status": "error", "error": f"There is no tool called {tool}"}
                plan = tools.WRITES[tool](self.world, **args)
            except (tools.ToolError, TypeError, ValueError) as e:
                return {"status": "error", "error": str(e)}
            step = {**base, "title": plan.title, "undo_class": plan.undo_class, "changes": plan.changes,
                    "reads": plan.reads, "facts": plan.facts}
            reason = self._hold_reason(tool, plan)
            if reason:
                self.journal.append("held", {**step, "changes": [], "hold_reason": reason["text"], "rule": reason["rule"]})
                return {"status": "held", "message": "A person must approve this. Do not retry it. Skip anything that depends on it."}
            self._execute(step)
            return {"status": "ok", "step": sid}

    def _hold_reason(self, tool, plan):
        for rule in self.journal.rules.values():
            if rule["enabled"] and guards.matches(rule, tool, plan.facts):
                return {"text": guards.describe(rule), "rule": rule["id"]}
        if plan.undo_class == tools.IRREVERSIBLE:
            return {"text": "This can't be taken back once it happens", "rule": None}
        return None

    def _crash(self, point):
        if self.crash_at == point:
            raise RuntimeError(f"simulated crash: {point}")

    def _execute(self, step):
        self.journal.append("intent", step)
        self._crash("after_intent")
        self.world.execute("BEGIN IMMEDIATE")
        try:
            for ch in step["changes"]:
                w.apply_change(self.world, ch)
            self.world.execute("COMMIT")
        except Exception as e:
            self.world.execute("ROLLBACK")
            self.journal.append("abort", {"id": step["id"], "error": str(e)})
            raise
        self._crash("after_apply")
        self.journal.append("commit", {"id": step["id"]})

    def recover(self):
        """Settle steps that were interrupted between the two databases."""
        for step in self.journal.ordered():
            if step["status"] != "intent":
                continue
            first, last = {}, {}
            for ch in step["changes"]:
                key = (ch["table"], ch["pk"])
                first.setdefault(key, ch["before"])
                last[key] = ch["after"]
            now = {k: w.get(self.world, *k) for k in first}
            if now == last:
                self.journal.append("commit", {"id": step["id"]})
            elif now == first:
                self.journal.append("abort", {"id": step["id"], "error": "Interrupted before anything changed"})
            else:
                self.journal.append("in_doubt", {"id": step["id"], "error": "Interrupted, and the rows have changed since"})
        for run in self.journal.runs.values():
            if run["status"] == "running":
                self.journal.append("run_end", {"id": run["id"], "status": "interrupted", "summary": "The server restarted during this run"})

    # --- approvals and people's own edits ----------------------------------
    def decide(self, sid, approve):
        with self.lock:
            self._idle()
            step = self.journal.steps.get(sid)
            if not step or step["status"] != "held":
                raise tools.ToolError("That step isn't waiting for approval")
            if not approve:
                self.journal.append("rejected", {"id": sid})
                return
            # Plan again: the world may have moved on while this was waiting.
            plan = tools.WRITES[step["tool"]](self.world, **step["args"])
            keep = {k: step[k] for k in ("id", "run", "actor", "tool", "args", "why", "hold_reason", "rule")}
            self._execute({**keep, "title": plan.title, "undo_class": plan.undo_class,
                           "changes": plan.changes, "reads": plan.reads, "facts": plan.facts, "approved": True})

    def edit(self, table, pk, column, value):
        with self.lock:
            self._idle()
            if column not in w.EDITABLE.get(table, ()):
                raise tools.ToolError("That cell can't be edited")
            row = w.get(self.world, table, pk)
            if not row:
                raise tools.ToolError("That row no longer exists")
            if table == "products":
                try:
                    value = float(value) if column == "price" else int(value)
                except ValueError:
                    raise tools.ToolError("Enter a number")
                if not 0 <= value < 1e6:
                    raise tools.ToolError("Enter a number from 0 to 999,999")
            value = value[:80] if isinstance(value, str) else value
            if row[column] == value:
                return
            self._execute({"id": self.journal.next_step_id(), "run": None, "actor": "person", "tool": "edit",
                           "args": {}, "why": "", "title": f"Set {row['name']}'s {column} to {self._show(value)}",
                           "undo_class": tools.REVERSIBLE, "reads": [], "facts": {},
                           "changes": [{"table": table, "pk": pk, "before": row, "after": {**row, column: value}}]})

    @staticmethod
    def _show(value):
        return f"{value:.10g}" if isinstance(value, float) else value

    def _idle(self):
        if self.running:
            raise Busy("The agent is still working")

    # --- undo --------------------------------------------------------------
    @staticmethod
    def _writes(step):
        return {(c["table"], c["pk"]) for c in step["changes"]}

    def _parents(self, step, steps):
        """Earlier steps whose rows this one read or changed."""
        touched = self._writes(step) | {tuple(r) for r in step["reads"]}
        return [s["id"] for s in steps if s["id"] < step["id"] and self._writes(s) & touched]

    def _undoable(self):
        return [s for s in self.journal.ordered() if s["actor"] == "agent" and s["status"] in ACTIVE]

    def dependents(self, targets):
        """Targets plus every later agent step built on them, however indirectly."""
        steps, chosen = self._undoable(), set(targets)
        for s in steps:  # id order, so one pass follows whole chains
            if s["id"] not in chosen and chosen & set(self._parents(s, steps)):
                chosen.add(s["id"])
        return chosen

    @staticmethod
    def _reverse(ch, current, compensate):
        """Build the change that takes `ch` back, given the row as it is now.

        Works field by field, so a teammate's edit to another column survives.
        """
        before, after = ch["before"], ch["after"]
        make = lambda new: {"table": ch["table"], "pk": ch["pk"], "before": current, "after": new}
        where = f"{ch['table']} {ch['pk']}"
        if after is None:
            if current is not None:
                raise w.ConflictError(f"{where} has been created again since")
            return make(before)
        if current is None:
            raise w.ConflictError(f"{where} has been deleted since")
        if before is None:
            if current != after:
                raise w.ConflictError(f"{where} was edited after the agent created it")
            return make({**current, "status": "voided"} if compensate else None)
        fields = [f for f in after if after[f] != before[f]]
        for f in fields:
            if current[f] != after[f]:
                raise w.ConflictError(f"someone changed the {f} on {where} to {Engine._show(current[f])} after the agent did")
        return make({**current, **{f: before[f] for f in fields}})

    def _rehearse(self, ids):
        """Do the undo inside a transaction and roll it back. Returns the real plan."""
        steps = {s["id"]: s for s in self._undoable()}
        undo, withdraw, permanent, conflicts, blocked, changes = [], [], [], [], {}, []
        self.world.execute("BEGIN IMMEDIATE")
        try:
            for sid in sorted(ids, reverse=True):
                step = steps[sid]
                if step["status"] == "held":
                    withdraw.append(sid)
                elif step["undo_class"] == tools.IRREVERSIBLE:
                    permanent.append(sid)
                elif sid in blocked:
                    conflicts.append({"id": sid, "why": blocked[sid]})
                else:
                    self.world.execute("SAVEPOINT s")
                    made = []
                    try:
                        for ch in reversed(step["changes"]):
                            inv = self._reverse(ch, w.get(self.world, ch["table"], ch["pk"]),
                                                step["undo_class"] == tools.COMPENSABLE)
                            w.apply_change(self.world, inv)
                            made.append(inv)
                        self.world.execute("RELEASE s")
                        undo.append(sid)
                        changes += made
                        continue
                    except w.ConflictError as e:
                        self.world.execute("ROLLBACK TO s")
                        self.world.execute("RELEASE s")
                        conflicts.append({"id": sid, "why": str(e)})
                if step["status"] == "committed" and sid not in permanent:
                    # This step stays, so whatever it stands on has to stay too.
                    for pid in self._parents(step, steps.values()):
                        blocked.setdefault(pid, f"step {sid} depends on it and can't be undone")
        finally:
            self.world.execute("ROLLBACK")
        return {"undo": undo, "withdraw": withdraw, "permanent": permanent, "conflicts": conflicts, "changes": changes}

    def preview(self, targets):
        with self.lock:
            self._idle()
            valid = {s["id"] for s in self._undoable()}
            targets = set(targets) & valid
            ids = self.dependents(targets)
            return {**self._rehearse(ids), "targets": sorted(targets), "pulled_in": sorted(ids - targets)}

    def undo(self, targets):
        with self.lock:
            plan = self.preview(targets)
            if not plan["undo"] and not plan["withdraw"]:
                raise tools.ToolError("Nothing in that selection can be undone")
            n = len(plan["undo"]) + len(plan["withdraw"])
            sid = self.journal.next_step_id()
            self._execute({"id": sid, "run": None, "actor": "person", "tool": "undo", "args": {}, "why": "",
                           "title": f"Undid {n} step{'s' if n != 1 else ''}", "undo_class": tools.REVERSIBLE, "reads": [],
                           "facts": {}, "changes": plan["changes"], "undoes": plan["undo"], "withdraws": plan["withdraw"]})
            return {"id": sid, **plan}

    def redo(self, sid):
        """Take back an undo. All or nothing."""
        with self.lock:
            self._idle()
            step = self.journal.steps.get(sid)
            if not step or step["tool"] != "undo" or step["status"] != "committed" or step.get("redone"):
                raise tools.ToolError("That isn't an undo that can be reversed")
            if any(s.get("undone_by") != sid for s in map(self.journal.steps.get, step["undoes"] + step["withdraws"])):
                raise tools.ToolError("That undo has already been reversed")
            changes = []
            self.world.execute("BEGIN IMMEDIATE")
            try:
                for ch in reversed(step["changes"]):
                    inv = self._reverse(ch, w.get(self.world, ch["table"], ch["pk"]), False)
                    w.apply_change(self.world, inv)
                    changes.append(inv)
            finally:
                self.world.execute("ROLLBACK")
            self._execute({"id": self.journal.next_step_id(), "run": None, "actor": "person", "tool": "redo", "args": {},
                           "why": "", "title": f"Put back what step {sid} undid", "undo_class": tools.REVERSIBLE,
                           "reads": [], "facts": {}, "changes": changes, "redoes": step["undoes"], "reholds": step["withdraws"]})

    # --- learning ----------------------------------------------------------
    def suggest_rule(self, undo_id):
        with self.lock:
            step = self.journal.steps.get(undo_id)
            if not step or step["tool"] != "undo":
                raise tools.ToolError("That isn't an undo step")
            steps = [s for s in self.journal.ordered() if s["actor"] == "agent" and s["status"] in ("committed", "undone")]
            rule = guards.learn(steps, set(step["undoes"]))
            return {**rule, "text": guards.describe(rule), "test": guards.backtest(rule, steps)} if rule else None

    def add_rule(self, undo_id):
        with self.lock:
            rule = self.suggest_rule(undo_id)  # rebuilt here, never trusted from the browser
            if not rule:
                raise tools.ToolError("There aren't enough examples to learn a rule from that undo")
            for r in self.journal.rules.values():
                if all(r[k] == rule[k] for k in ("tools", "fact", "op", "value")):
                    raise tools.ToolError("You already have this rule")
            rid = f"G{len(self.journal.rules) + 1}"
            self.journal.append("rule", {"id": rid, "enabled": True, **rule})
            return rid

    def toggle_rule(self, rid, enabled):
        with self.lock:
            if rid not in self.journal.rules:
                raise tools.ToolError("No such rule")
            self.journal.append("rule", {"id": rid, "enabled": bool(enabled)})

    # --- for the interface -------------------------------------------------
    def state(self):
        with self.lock:
            steps = self.journal.ordered()
            live = self._undoable()
            out = [{**{k: v for k, v in s.items() if k != "reads"},
                    "parents": self._parents(s, live) if s["actor"] == "agent" and s["status"] in ACTIVE else []}
                   for s in steps]
            return {"running": self.running, "runs": list(self.journal.runs.values()), "steps": out,
                    "rules": list(self.journal.rules.values()),
                    "world": {t: w.rows(self.world, t) for t in w.TABLES}}

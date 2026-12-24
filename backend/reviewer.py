"""Second opinion: which steps of a run look like mistakes?

The model only suggests steps. It can't undo anything, and any step number it
invents is dropped. Without a key, a small built-in check looks for the two
signals disagreeing: a stale login next to recent orders, or a very large price cut.
"""
import json

from . import agent

PROMPT = """You audit the work of an AI agent at a small tea shop. You get its goal and the changes it made,
with facts recorded at the time. Find changes that probably don't match what the owner wanted: people
or items wrongly included, wrong amounts, or a proxy that contradicts better evidence. Correct work is
common, so an empty list is a good answer. Reply with JSON only:
{"steps":[{"id":<step number>,"why":"<under 20 words, citing the facts>"}],"summary":"<one sentence>"}"""


def builtin(steps):
    out = []
    for s in steps:
        f = s["facts"]
        if f.get("days_since_login", 0) > 180 and f.get("days_since_last_order", 9999) < 90:
            out.append({"id": s["id"], "why": f"Ordered {f['days_since_last_order']} days ago, so this customer is active."})
        elif f.get("price_cut_percent", 0) > 50:
            out.append({"id": s["id"], "why": f"The price fell by {f['price_cut_percent']:g}%."})
    return out


def review(engine, rid, client=None):
    with engine.lock:
        run = engine.journal.runs[rid]
        steps = [s for s in engine.journal.ordered() if s["run"] == rid and s["status"] in ("committed", "held") and s["actor"] == "agent"]
    if not steps:
        return {"by": "check", "steps": [], "summary": "There are no active changes to review."}
    note = ""
    if agent.available():
        lines = [{"id": s["id"], "action": s["title"], "agent_reason": s["why"], "facts": s["facts"], "status": s["status"]} for s in steps]
        try:
            msg = agent.chat([{"role": "system", "content": PROMPT},
                              {"role": "user", "content": json.dumps({"goal": run["goal"], "changes": lines}, ensure_ascii=False)}],
                             client, response_format={"type": "json_object"})
            data = json.loads(msg.get("content") or "{}")
            valid, found = {s["id"] for s in steps}, {}
            for x in data.get("steps", []):
                if isinstance(x, dict) and x.get("id") in valid:
                    found[x["id"]] = {"id": x["id"], "why": str(x.get("why", ""))[:200]}
            return {"by": "model", "steps": list(found.values()), "summary": str(data.get("summary", ""))[:300]}
        except (agent.ModelError, ValueError, AttributeError, TypeError):
            note = " The AI reviewer didn't answer, so this is the built-in check."
    found = builtin(steps)
    text = f"{len(found)} of {len(steps)} steps don't fit the facts." if found else "Nothing stands out."
    return {"by": "check", "steps": found, "summary": text + note}

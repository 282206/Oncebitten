"""Two ways to drive the tools: a live model on Groq, or a scripted replay.

The replay exists so the demo works without a key and shows the same mistake
every time. It uses the same engine, tools and rules; only the decisions are fixed.
"""
import json
import os
import time

import httpx

from . import tools

URL = "https://api.groq.com/openai/v1/chat/completions"
MAX_TURNS, MAX_STEPS = 30, 60

SYSTEM = """You run back-office tasks for a small Indian tea shop using the tools provided.
Do the task fully, then reply with one or two plain sentences saying what you did.
Look things up before changing them. Orders must be cancelled before they are refunded, and a
customer with an open order can't be deleted. If a tool returns "held", a person has to approve
that step: do not retry it, skip whatever depends on it, and carry on with the rest."""


class ModelError(Exception):
    pass


def available():
    return bool(os.getenv("GROQ_API_KEY"))


def chat(messages, client=None, **extra):
    key = os.getenv("GROQ_API_KEY")
    if not key:
        raise ModelError("No GROQ_API_KEY is set")
    body = {"model": os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"), "messages": messages, "temperature": 0.2, **extra}
    http = client or httpx.Client(timeout=60)
    try:
        for attempt in range(3):
            r = http.post(URL, json=body, headers={"Authorization": f"Bearer {key}"})
            if r.status_code != 429 or attempt == 2:
                break
            try:
                wait = float(r.headers.get("retry-after", 2))
            except ValueError:
                wait = 2
            time.sleep(min(wait, 15))
        if r.status_code == 429:
            raise ModelError("The model is rate limited. Try again in a minute, or use the replay")
        if r.status_code >= 400:
            raise ModelError(f"The model returned error {r.status_code}")
        return r.json()["choices"][0]["message"]
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
        raise ModelError(f"Couldn't reach the model ({type(e).__name__})")
    finally:
        if client is None:
            http.close()


def run_live(engine, rid, goal, client=None):
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": goal}]
    used = 0
    for _ in range(MAX_TURNS):
        msg = chat(messages, client, tools=tools.SPECS)
        calls = msg.get("tool_calls") or []
        if not calls:
            return msg.get("content") or "Finished."
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for c in calls:
            used += 1
            if used > MAX_STEPS:
                return f"Stopped after {MAX_STEPS} steps, which is the limit."
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
                if not isinstance(args, dict):
                    raise ValueError
            except ValueError:
                result = {"status": "error", "error": "The arguments weren't valid JSON"}
            else:
                result = engine.call(rid, c["function"]["name"], args, (msg.get("content") or "")[:300])
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result)[:6000]})
    return "Stopped after too many turns."


# --- replays ---------------------------------------------------------------
def replay_cleanup(engine, rid, pause):
    """The mistake: 'inactive' is judged by logins, which miss phone and shop customers."""
    found = engine.call(rid, "find_customers", {"min_days_since_login": 365},
                        "Customers with no login for a year look inactive.")["result"]
    done = held = 0
    for c in found:
        pause()
        orders = engine.call(rid, "list_orders", {"customer_id": c["id"]})["result"]
        stopped = False
        for o in (o for o in orders if o["status"] == "open"):
            for tool, why in (("cancel_order", "An open order blocks the deletion, so I'll cancel it."),
                              ("issue_refund", "The order was cancelled, so I'll return the money.")):
                pause()
                if engine.call(rid, tool, {"order_id": o["id"]}, why)["status"] != "ok":
                    stopped = True
                    break
        if stopped:
            held += 1
            continue
        pause()
        why = f"No login for {c['days_since_login']} days."
        if engine.call(rid, "delete_customer", {"customer_id": c["id"]}, why)["status"] != "ok":
            held += 1
            continue
        done += 1
        pause()
        engine.call(rid, "send_email", {
            "to": c["name"].lower().replace(" ", ".") + "@example.com", "subject": "Your account has been closed",
            "body": f"Hi {c['name'].split()[0]}, we've closed your account because it was inactive.",
            "customer_id": c["id"]}, "Let them know.")
    tail = f" {held} are waiting for your approval." if held else ""
    return f"Removed {done} inactive customers.{tail}"


def replay_discount(engine, rid, pause):
    """The mistake: a decimal point slips on two of the six prices."""
    found = engine.call(rid, "list_products", {"category": "green"}, "Find the green teas.")["result"]
    done = held = 0
    for p in found:
        pause()
        price = round(p["price"] * 0.85, 2)
        if p["id"] in ("P02", "P05"):
            price = round(price / 10, 2)
        ok = engine.call(rid, "update_price", {"product_id": p["id"], "new_price": price}, "15% off.")["status"] == "ok"
        done, held = done + ok, held + (not ok)
    tail = f" {held} are waiting for your approval." if held else ""
    return f"Put {done} green teas on a 15% discount.{tail}"


REPLAYS = {
    "cleanup": ("Clean up our customer list. Remove inactive customers, cancel and refund anything they have open, and let them know.", replay_cleanup),
    "discount": ("Put all our green teas on a 15% discount for the weekend.", replay_discount),
}

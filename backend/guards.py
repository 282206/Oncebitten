"""Rules that hold a step for a person, and how they are learned from an undo.

Learning is a one-level decision tree (a decision stump). Steps the person
undid are the bad examples; steps of the same kind they kept are the good ones.
For every numeric fact all of them share, every split point is scored by
balanced accuracy, and ties go to the split with the widest gap.
"""
FACTS = {
    "days_since_last_order": "days since the customer's last order",
    "days_since_login": "days since the customer's last login",
    "lifetime_spend": "customer's lifetime spend in ₹",
    "price_cut_percent": "price cut in %",
    "old_price": "current price in ₹",
    "stock": "units in stock",
}
TOOL_NAMES = {
    "cancel_order": "cancel an order", "issue_refund": "issue a refund",
    "delete_customer": "delete a customer", "update_price": "change a price", "send_email": "send an email",
}


def matches(rule, tool, facts):
    value = facts.get(rule["fact"])
    if tool not in rule["tools"] or value is None:
        return False
    return value < rule["value"] if rule["op"] == "<" else value > rule["value"]


def describe(rule):
    names = [TOOL_NAMES.get(t, t) for t in rule["tools"]]
    what = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
    word = "under" if rule["op"] == "<" else "over"
    return f"Ask me before you {what} when {FACTS.get(rule['fact'], rule['fact'])} is {word} {rule['value']:g}"


def backtest(rule, steps):
    """Replay a rule over past steps: which mistakes would it have caught?"""
    seen = [s for s in steps if s["tool"] in rule["tools"] and s["status"] in ("committed", "undone")]
    hit = [s for s in seen if matches(rule, s["tool"], s["facts"])]
    bad = [s for s in seen if s["status"] == "undone"]
    return {
        "caught": sum(s["status"] == "undone" for s in hit), "mistakes": len(bad),
        "false_alarms": sum(s["status"] == "committed" for s in hit), "kept": len(seen) - len(bad),
    }


def learn(steps, undone_ids):
    """Return the best rule separating the undone steps from the kept ones, or None."""
    bad = [s for s in steps if s["id"] in undone_ids and s["status"] == "undone" and s.get("facts")]
    tools = sorted({s["tool"] for s in bad})
    good = [s for s in steps if s["tool"] in tools and s["status"] == "committed" and s.get("facts")]
    if not bad or not good:
        return None
    shared = set.intersection(*(set(s["facts"]) for s in bad + good))
    best, best_score = None, (0.0, 0.0)
    for fact in sorted(shared):
        values = sorted({s["facts"][fact] for s in bad + good})
        spread = (values[-1] - values[0]) or 1
        for lo, hi in zip(values, values[1:]):
            cut = round((lo + hi) / 2, 1)
            for op in "<>":
                rule = {"tools": tools, "fact": fact, "op": op, "value": cut}
                recall = sum(matches(rule, s["tool"], s["facts"]) for s in bad) / len(bad)
                spared = sum(not matches(rule, s["tool"], s["facts"]) for s in good) / len(good)
                score = (round((recall + spared) / 2, 6), (hi - lo) / spread)
                if score > best_score:
                    best, best_score = rule, score
    # A rule barely better than a coin toss would only teach the person to ignore it.
    return best if best and best_score[0] >= 0.75 else None

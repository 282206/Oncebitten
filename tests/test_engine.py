import json

import httpx
import pytest

from backend import agent, guards, reviewer, tools
from backend import world as w
from backend.engine import Engine


@pytest.fixture
def eng(tmp_path):
    return Engine(str(tmp_path))


def snapshot(e, *skip):
    return {t: w.rows(e.world, t) for t in w.TABLES if t not in skip}


def play(e, name):
    goal, script = agent.REPLAYS[name]
    rid = e.start_run(goal, "replay")
    e.end_run(rid, "done", script(e, rid, lambda: None))
    return rid


def find(e, tool, status="committed", **args):
    return [s["id"] for s in e.journal.ordered() if s["tool"] == tool and s["status"] == status
            and all(s["args"].get(k) == v for k, v in args.items())]


def test_undoing_everything_restores_the_shop(eng):
    before = snapshot(eng, "refunds")
    play(eng, "cleanup")
    assert len(w.rows(eng.world, "customers")) == 3
    eng.undo([s["id"] for s in eng.journal.ordered()])
    assert snapshot(eng, "refunds") == before
    assert {r["status"] for r in w.rows(eng.world, "refunds")} == {"voided"}


def test_undo_pulls_in_the_whole_chain(eng):
    play(eng, "cleanup")
    cancel = find(eng, "cancel_order", order_id="O101")
    p = eng.preview(cancel)
    got = {eng.journal.steps[i]["tool"] for i in p["pulled_in"]}
    assert got == {"issue_refund", "delete_customer", "send_email"}
    assert len(p["undo"]) == 3 and len(p["withdraw"]) == 1


def test_undo_leaves_unrelated_work_alone(eng):
    play(eng, "cleanup")
    eng.undo(find(eng, "cancel_order"))
    names = {c["name"] for c in w.rows(eng.world, "customers")}
    assert {"Priya Nair", "Farhan Qureshi", "Meena Pillai"} <= names
    assert not {"Rohit Bansal", "Kabir Sethi", "Dev Patel", "Vikram Joshi"} & names


def test_preview_changes_nothing(eng):
    play(eng, "cleanup")
    before = snapshot(eng)
    eng.preview(find(eng, "cancel_order"))
    assert snapshot(eng) == before


def test_redo_returns_to_the_state_before_the_undo(eng):
    play(eng, "cleanup")
    before = snapshot(eng)
    u = eng.undo(find(eng, "cancel_order"))
    eng.redo(u["id"])
    assert snapshot(eng) == before
    with pytest.raises(tools.ToolError):
        eng.redo(u["id"])
    eng.undo(find(eng, "cancel_order"))  # and it can be undone again


def test_teammates_edit_to_another_column_survives(eng):
    play(eng, "discount")
    eng.edit("products", "P02", "stock", "12")
    eng.undo(find(eng, "update_price", product_id="P02"))
    p = w.get(eng.world, "products", "P02")
    assert (p["price"], p["stock"]) == (450, 12)


def test_teammates_edit_to_the_same_column_is_never_overwritten(eng):
    play(eng, "discount")
    eng.edit("products", "P02", "price", "400")
    p = eng.preview(find(eng, "update_price"))
    assert [c["id"] for c in p["conflicts"]] == find(eng, "update_price", product_id="P02")
    eng.undo(find(eng, "update_price"))
    assert w.get(eng.world, "products", "P02")["price"] == 400
    assert w.get(eng.world, "products", "P05")["price"] == 340


def test_a_conflict_keeps_the_steps_underneath_it(eng):
    rid = eng.start_run("x", "live")
    eng.call(rid, "update_price", {"product_id": "P01", "new_price": 400})
    eng.call(rid, "update_price", {"product_id": "P01", "new_price": 300})
    eng.end_run(rid, "done", "")
    eng.edit("products", "P01", "price", "350")
    p = eng.preview(find(eng, "update_price"))
    assert not p["undo"] and len(p["conflicts"]) == 2


def test_email_waits_and_a_sent_one_is_reported_as_permanent(eng):
    play(eng, "cleanup")
    held = find(eng, "send_email", "held", customer_id="C01")
    assert not w.rows(eng.world, "outbox")
    eng.decide(held[0], True)
    assert len(w.rows(eng.world, "outbox")) == 1
    p = eng.preview(find(eng, "cancel_order", order_id="O101"))
    assert p["permanent"] == held and len(p["undo"]) == 3


def test_learned_rule_stops_the_same_mistake(eng):
    play(eng, "cleanup")
    u = eng.undo(find(eng, "cancel_order"))
    rule = eng.suggest_rule(u["id"])
    assert rule["fact"] == "days_since_last_order" and rule["op"] == "<"
    assert rule["test"] == {"caught": 9, "mistakes": 9, "false_alarms": 0, "kept": 4}
    eng.add_rule(u["id"])
    before = snapshot(eng)
    play(eng, "cleanup")
    assert snapshot(eng) == before
    assert len(find(eng, "cancel_order", "held")) == 3


def test_rule_survives_a_full_undo_and_separates_good_from_bad(eng):
    play(eng, "cleanup")
    eng.add_rule(eng.undo(find(eng, "cancel_order"))["id"])
    eng.undo([s["id"] for s in eng.journal.ordered()])
    assert len(w.rows(eng.world, "customers")) == 10
    play(eng, "cleanup")
    left = {c["id"] for c in w.rows(eng.world, "customers")}
    assert left == {"C01", "C02", "C04", "C05", "C07", "C09"}


def test_rule_can_be_switched_off(eng):
    play(eng, "discount")
    u = eng.undo(find(eng, "update_price", product_id="P02") + find(eng, "update_price", product_id="P05"))
    rid = eng.add_rule(u["id"])
    assert eng.journal.rules[rid]["fact"] == "price_cut_percent"
    r = eng.start_run("x", "live")
    big = {"product_id": "P07", "new_price": 39}
    assert eng.call(r, "update_price", big)["status"] == "held"
    eng.toggle_rule(rid, False)
    assert eng.call(r, "update_price", big)["status"] == "ok"
    eng.end_run(r, "done", "")


def test_no_rule_without_good_examples(eng):
    play(eng, "discount")
    u = eng.undo(find(eng, "update_price"))
    assert eng.suggest_rule(u["id"]) is None


@pytest.mark.parametrize("point,status,price", [("after_intent", "aborted", 480), ("after_apply", "committed", 400)])
def test_crash_recovery(tmp_path, point, status, price):
    e = Engine(str(tmp_path))
    rid = e.start_run("x", "live")
    e.crash_at = point
    with pytest.raises(RuntimeError):
        e.call(rid, "update_price", {"product_id": "P01", "new_price": 400})
    again = Engine(str(tmp_path))
    assert [s["status"] for s in again.journal.ordered()] == [status]
    assert w.get(again.world, "products", "P01")["price"] == price
    assert again.journal.runs[rid]["status"] == "interrupted" and not again.running


def test_crash_during_undo_recovers(tmp_path):
    e = Engine(str(tmp_path))
    play(e, "cleanup")
    e.crash_at = "after_apply"
    with pytest.raises(RuntimeError):
        e.undo(find(e, "cancel_order"))
    again = Engine(str(tmp_path))
    assert len(find(again, "cancel_order", "undone")) == 3
    assert w.get(again.world, "customers", "C01")


def test_tampering_is_detected(eng):
    play(eng, "discount")
    assert eng.journal.verify()[0]
    eng.journal.conn.execute("UPDATE events SET payload=replace(payload,'38.25','382.5') WHERE seq=5")
    ok, _, bad = eng.journal.verify()
    assert not ok and bad == 5


def fake_model(*replies):
    queue = list(replies)
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": queue.pop(0)}]})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    client.seen = seen
    return client


def test_live_agent_loop(eng, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    call = lambda i, name, args: {"id": i, "type": "function", "function": {"name": name, "arguments": args}}
    client = fake_model(
        {"content": "", "tool_calls": [call("a", "update_price", '{"product_id":"P01","new_price":408}'),
                                       call("b", "update_price", "not json"), call("c", "nope", "{}"),
                                       call("d", "update_price", '{"wrong":1}')]},
        {"content": "Done."})
    rid = eng.start_run("x", "live")
    assert agent.run_live(eng, rid, "x", client) == "Done."
    eng.end_run(rid, "done", "")
    assert w.get(eng.world, "products", "P01")["price"] == 408
    results = [json.loads(m["content"])["status"] for m in client.seen[1]["messages"] if m["role"] == "tool"]
    assert results == ["ok", "error", "error", "error"]


def test_reviewer_drops_invented_steps(eng, monkeypatch):
    rid = play(eng, "discount")
    monkeypatch.setenv("GROQ_API_KEY", "test")
    real = find(eng, "update_price", product_id="P02")[0]
    client = fake_model({"content": json.dumps({"steps": [{"id": real, "why": "91% cut"}, {"id": 999, "why": "x"}], "summary": "s"})})
    assert [s["id"] for s in reviewer.review(eng, rid, client)["steps"]] == [real]


def test_builtin_review_finds_the_planted_mistakes(eng, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    rid = play(eng, "cleanup")
    ids = {s["id"] for s in reviewer.review(eng, rid)["steps"]}
    customers = {s["args"].get("customer_id") for s in eng.journal.ordered() if s["id"] in ids} - {None}
    assert customers == {"C01", "C04", "C07"}


def test_stump_prefers_the_widest_gap():
    mk = lambda i, st, a, b: {"id": i, "tool": "t", "status": st, "facts": {"a": a, "b": b}}
    steps = [mk(1, "undone", 1, 10), mk(2, "undone", 2, 11), mk(3, "committed", 100, 12), mk(4, "committed", 101, 13)]
    assert guards.learn(steps, {1, 2})["fact"] == "a"

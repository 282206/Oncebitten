import time

import pytest
from fastapi.testclient import TestClient

from backend import main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(main, "DATA", tmp_path)
    monkeypatch.setattr(main, "PAUSE", 0)
    c = TestClient(main.app)
    c.headers["X-Session"] = c.post("/api/session").json()["session"]
    return c


def finish(c):
    for _ in range(200):
        s = c.get("/api/state").json()
        if not s["running"]:
            return s
        time.sleep(0.02)
    raise AssertionError("run never finished")


def test_full_story(client):
    rid = client.post("/api/run", json={"replay": "cleanup"}).json()["run"]
    assert len(finish(client)["world"]["customers"]) == 3
    bad = [s["id"] for s in client.post(f"/api/run/{rid}/review").json()["steps"]]
    done = client.post("/api/undo", json={"steps": bad}).json()
    assert done["rule"]["test"]["caught"] == 9
    assert client.post(f"/api/undo/{done['id']}/rule").status_code == 200
    assert client.post(f"/api/undo/{done['id']}/rule").status_code == 409
    client.post("/api/run", json={"replay": "cleanup"})
    s = finish(client)
    assert len(s["world"]["customers"]) == 6
    assert client.get("/api/verify").json()["ok"]


def test_visitors_are_isolated(client):
    client.post("/api/edit", json={"table": "customers", "id": "C01", "column": "city", "value": "Goa"})
    other = client.post("/api/session").json()["session"]
    cust = client.get("/api/state", headers={"X-Session": other}).json()["world"]["customers"]
    assert cust[0]["city"] == "Kochi"


@pytest.mark.parametrize("sid", ["", "../../etc", "A" * 32])
def test_bad_sessions_are_refused(client, sid):
    assert client.get("/api/state", headers={"X-Session": sid}).status_code == 400


def test_bad_input(client):
    assert client.post("/api/run", json={"goal": "do it"}).status_code == 400
    assert client.post("/api/undo", json={"steps": [99]}).status_code == 409
    e = {"table": "customers", "id": "C01", "column": "id", "value": "x"}
    assert client.post("/api/edit", json=e).status_code == 409
    assert client.post("/api/edit", json={**e, "table": "products", "id": "P01", "column": "price", "value": "abc"}).status_code == 409


def test_reset(client):
    client.post("/api/run", json={"replay": "discount"})
    finish(client)
    client.post("/api/reset")
    assert client.get("/api/state").json()["steps"] == []

"""Web review workspace: scan, review queue and human decisions over the API."""

import time

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REGWATCH_OUT", str(tmp_path / "out"))
    import importlib

    import regwatch.config as cfg
    importlib.reload(cfg)
    import ui.server as srv
    importlib.reload(srv)
    c = TestClient(srv.app)
    c.post("/api/run")
    for _ in range(100):
        if c.get("/api/state").json()["status"] != "running":
            break
        time.sleep(0.1)
    return c


def _state(c):
    return c.get("/api/state").json()


def test_scan_fills_queue_sorted_by_urgency(client):
    s = _state(client)
    assert s["status"] == "done"
    keys = [i["status_key"] for i in s["items"]]
    assert keys[0] == "overdue" and keys[-1] == "archived"
    assert s["kpis"]["awaiting"] == sum(1 for i in s["items"] if i["phase"] == "live" and not i["decision"])


def test_retrieval_date_is_not_shown_as_published(client):
    dfsa = next(i for i in _state(client)["items"] if i["doc_id"] == "DFSA-LETTER-FIT-PROPER")
    assert dfsa["published"] is None and "retrieved" in dfsa["published_note"]


def test_undated_guidance_is_flagged_deadline_unknown(client):
    ai = next(i for i in _state(client)["items"] if i["doc_id"] == "CBUAE-AI-GN-2026")
    assert ai["applies"] is None and ai["status_key"] == "unknown"


def test_stated_application_date_is_used(client):
    fatf = next(i for i in _state(client)["items"] if i["regulator"] == "FATF")
    assert fatf["applies"] == "2030-12-31" and fatf["applies_note"] == "stated in the text"


def test_not_applicable_requires_a_note_and_decides_once(client):
    s = _state(client)
    na = next(i for i in s["items"] if i["status_key"] == "proposed_na")
    assert client.post("/api/decision", json={"thread_id": na["id"], "action": "reject"}).status_code == 400
    r = client.post("/api/decision", json={"thread_id": na["id"], "action": "reject",
                                           "comment": "Investor alert, no firm obligation."})
    assert r.status_code == 200
    item = next(i for i in r.json()["items"] if i["id"] == na["id"])
    assert item["status_key"] == "rejected" and not item["tasks"]
    assert client.post("/api/decision", json={"thread_id": na["id"], "action": "approve"}).status_code == 409


def test_approval_creates_the_proposed_tasks(client):
    s = _state(client)
    item = next(i for i in s["items"] if i["status_key"] == "overdue")
    proposed = sorted(t["owner"] for t in item["proposed_tasks"])
    r = client.post("/api/decision", json={"thread_id": item["id"], "action": "approve"})
    done = next(i for i in r.json()["items"] if i["id"] == item["id"])
    created = sorted("Unassigned (gap)" if t["owner"] == "compliance-triage" else t["owner"]
                     for t in done["tasks"])
    assert created == proposed
    assert {(t["due"], t["priority"]) for t in done["tasks"]} == \
        {(t["due"], t["priority"]) for t in item["proposed_tasks"]}
    assert [a["action"] for a in done["trail"]].count("sent for approval") == 1


def test_my_tasks_lists_every_created_task_linked_to_its_item(client):
    """'My tasks' view: every task in the tracker appears once, with owner, due
    date, priority and a link back to the regulation it came from."""
    assert _state(client)["tasks"] == []
    item = next(i for i in _state(client)["items"] if i["status_key"] == "overdue")
    s = client.post("/api/decision", json={"thread_id": item["id"], "action": "approve"}).json()
    done = next(i for i in s["items"] if i["id"] == item["id"])
    rows = [t for t in s["tasks"] if t["item_id"] == item["id"]]
    assert {t["task_id"] for t in rows} == {t["id"] for t in done["tasks"]}
    assert len(s["tasks"]) == s["kpis"]["open_tasks"]
    for t in rows:
        assert t["owner"] and t["due"] and t["priority"] in ("P1", "P2", "P3")
        assert t["regulator"] == item["regulator"]
        assert t["unassigned"] == (t["owner"] == "compliance-triage")
    dues = [t["due"] or "9999" for t in s["tasks"]]
    assert dues == sorted(dues)


def test_gaps_sources_and_audit_views_have_data(client):
    s = _state(client)
    # Gaps: every gap/weak impact box of an open item appears, gaps first per item.
    expected = sum(1 for i in s["items"] if i["status_key"] not in ("archived", "rejected", "proposed_na")
                   for m in i["impact"] if m["kind"] in ("gap", "weak"))
    assert len(s["gaps_list"]) == expected > 0
    assert all(g["kind"] == "gap" or g["owner"] for g in s["gaps_list"])
    # Sources: every real regulator feed, healthy after a clean scan.
    assert {x["name"] for x in s["sources_list"]} == {"CBUAE", "CBUAE (Arabic)", "SCA", "FATF",
                                                       "DFSA", "VARA"}
    assert all(x["ok"] for x in s["sources_list"])
    assert sum(x["publications"] for x in s["sources_list"]) == len(s["items"])
    # Audit trail: hash chain verified, newest first, decisions show up.
    item = next(i for i in s["items"] if i["status_key"] == "overdue")
    s = client.post("/api/decision", json={"thread_id": item["id"], "action": "approve"}).json()
    a = s["audit"]
    assert a["ok"] is True and a["count"] == len(a["rows"])
    assert [r["ts"] for r in a["rows"]] == sorted((r["ts"] for r in a["rows"]), reverse=True)
    assert any(r["doc_id"] == item["doc_id"] and "decision" in r["action"] for r in a["rows"])


def test_no_decision_while_a_scan_is_running(client):
    """A decision during a rescan would be written into the log the new scan
    replaces and break the hash chain, so it is refused until the scan ends."""
    import ui.server as srv
    item = next(i for i in _state(client)["items"] if i["status_key"] == "overdue")
    srv.ws.status = "running"
    try:
        r = client.post("/api/decision", json={"thread_id": item["id"], "action": "approve"})
        assert r.status_code == 409 and "scan" in r.json()["detail"].lower()
    finally:
        srv.ws.status = "done"
    assert client.post("/api/decision", json={"thread_id": item["id"], "action": "approve"}).status_code == 200
    assert _state(client)["audit"]["ok"] is True


def test_reviewer_assigns_owners_before_approval_and_reassigns_after(client):
    s = _state(client)
    assert "Group MLRO" in s["owners"]
    item = next(i for i in s["items"] if i["status_key"] == "overdue")
    gap = next(t for t in item["proposed_tasks"] if t["owner"].startswith("Unassigned"))
    # Assign the gap to a named person before approving.
    s = client.post("/api/decision", json={"thread_id": item["id"], "action": "approve",
                                           "owners": {gap["key"]: "Head of Compliance"}}).json()
    done = next(i for i in s["items"] if i["id"] == item["id"])
    mine = [t for t in done["tasks"] if t["key"] == gap["key"]]
    assert mine and all(t["owner"] == "Head of Compliance" for t in mine)
    assert not any(t["owner"] == "Head of Compliance" for t in done["tasks"] if t["key"] != gap["key"])
    # The tracker and My tasks agree.
    row = next(t for t in s["tasks"] if t["task_id"] == mine[0]["id"])
    assert row["owner"] == "Head of Compliance" and row["unassigned"] is False
    # Reassign afterwards, then clear it back to unassigned.
    s = client.post("/api/task/assign", json={"task_id": mine[0]["id"], "owner": "Group MLRO"}).json()
    assert next(t for t in s["tasks"] if t["task_id"] == mine[0]["id"])["owner"] == "Group MLRO"
    s = client.post("/api/task/assign", json={"task_id": mine[0]["id"], "owner": ""}).json()
    assert next(t for t in s["tasks"] if t["task_id"] == mine[0]["id"])["unassigned"] is True
    # Every change is in the (intact) audit trail with the reviewer's name.
    acts = [r for r in s["audit"]["rows"] if r["action"] in ("task assigned", "task reassigned")]
    assert len(acts) == 3 and all(r["actor"].startswith("human:") for r in acts)
    assert s["audit"]["ok"] is True
    assert client.post("/api/task/assign", json={"task_id": "nope", "owner": "x"}).status_code == 404


def test_decision_is_signed_with_the_typed_name(client):
    item = next(i for i in _state(client)["items"] if i["status_key"] == "overdue")
    keys = [t["key"] for t in item["proposed_tasks"]]
    s = client.post("/api/decision", json={"thread_id": item["id"], "action": "approve",
                                           "reviewer": "Anastasia Shilo",
                                           "owners": {k: "Anastasia Shilo" for k in keys}}).json()
    done = next(i for i in s["items"] if i["id"] == item["id"])
    assert done["decision"]["reviewer"] == "Anastasia Shilo"
    assert {t["owner"] for t in s["tasks"] if t["item_id"] == item["id"]} == {"Anastasia Shilo"}
    actors = {r["actor"] for r in s["audit"]["rows"] if r["doc_id"] == item["doc_id"]}
    assert "human:Anastasia Shilo" in actors


def _rescan(c):
    c.post("/api/run")
    for _ in range(100):
        if c.get("/api/state").json()["status"] != "running":
            break
        time.sleep(0.1)
    return c.get("/api/state").json()


def test_history_persists_across_scans_and_decided_items_are_not_reviewed_twice(client):
    s = _state(client)
    n_items = len(s["items"])
    item = next(i for i in s["items"] if i["status_key"] == "overdue")
    s = client.post("/api/decision", json={"thread_id": item["id"], "action": "approve",
                                           "reviewer": "Anastasia Shilo"}).json()
    task_ids = {t["task_id"] for t in s["tasks"]}
    events = s["audit"]["count"]
    s = _rescan(client)
    # The approved version is not queued again; nothing else is lost.
    assert item["doc_id"] not in {i["doc_id"] for i in s["items"]}
    assert "already handled" in s["message"]
    assert task_ids <= {t["task_id"] for t in s["tasks"]}
    assert s["audit"]["ok"] is True and s["audit"]["count"] > events
    assert len(s["items"]) < n_items


def test_health_endpoint_reports_integrity(client):
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and h["audit_chain_ok"] is True and h["audit_events"] > 0
    assert h["sources_down"] == [] and h["scan"] == "done"

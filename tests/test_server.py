from fastapi.testclient import TestClient

from agent.server import app

client = TestClient(app)


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_resolved_alerts_are_ignored():
    body = {"alerts": [{"status": "resolved", "labels": {"alertname": "X", "namespace": "shop", "pod": "api-7bd844644c-6xzhc"},
                        "startsAt": "2026-12-30T21:00:00.123456789Z"}]}
    r = client.post("/alertmanager", json=body)
    assert r.json()["incidents"] == 0


def test_approve_is_disabled_in_shadow_mode():
    r = client.post("/approve/abc", headers={"X-Approve-Token": "x"})
    assert r.status_code == 403


def test_metrics_endpoint():
    r = client.get("/metrics")
    assert r.status_code == 200 and "aiops_alerts_received_total" in r.text


def test_duplicate_incident_is_skipped():
    from agent.server import recently_investigated
    key = ("shop", "dedup-test")
    assert recently_investigated(key) is False
    assert recently_investigated(key) is True

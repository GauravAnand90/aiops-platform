"""HTTP service: receives Alertmanager webhooks, investigates, reports, and handles approvals."""
import logging
import os
import secrets
import threading
import time

import requests
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from agent import actions, metrics
from agent.grouping import describe_group, group_alerts
from agent.investigate import investigate

MODE = os.environ.get("AGENT_MODE", "shadow")  # shadow: report only. approve: may propose rollbacks.
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")
APPROVE_TOKEN = os.environ.get("APPROVE_TOKEN")
PENDING_TTL = 900

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("aiops")
app = FastAPI(title="aiops investigation agent")
pending = {}                 # investigation id -> (namespace, deployment, expires_at)
one_at_a_time = threading.Lock()  # keeps load and model cost predictable
DEDUP_SECONDS = int(os.environ.get("DEDUP_SECONDS", "900"))
recent = {}


def recently_investigated(key):
    """True if this (namespace, workload) was investigated in the last DEDUP_SECONDS."""
    now = time.time()
    if now - recent.get(key, 0) < DEDUP_SECONDS:
        return True
    recent[key] = now
    return False


def notify(text):
    log.info(text)
    if SLACK_WEBHOOK_URL:
        try:
            requests.post(SLACK_WEBHOOK_URL, json={"text": text}, timeout=10)
        except requests.RequestException as e:
            log.warning(f"slack post failed: {e}")


def format_finding(f, s, extra=""):
    evidence = "\n".join(f"  - {e}" for e in f.get("evidence", [])[:5])
    tag = "[shadow] " if MODE == "shadow" else ""
    status = "ESCALATED to on-call" if f.get("escalate") else "not escalated"
    return (f"{tag}{f.get('root_cause_category')} on {f.get('affected_object')} "
            f"(confidence {f.get('confidence')}, {status})\n"
            f"{f.get('summary')}\nEvidence:\n{evidence}\nNext step: {f.get('next_step')}\n"
            f"[investigation {s['investigation']}, {s['tool_calls']} tool calls, {s['seconds']}s, {s['model']}]{extra}")


def run_group(text):
    with one_at_a_time:
        finding, stats = investigate(text, verbose=False)
    metrics.INVESTIGATIONS.labels(finding.get("root_cause_category", "none"),
                                  str(bool(finding.get("escalate"))).lower()).inc()
    metrics.INV_SECONDS.observe(stats["seconds"])
    metrics.TOKENS.labels("input").inc(stats.get("input_tokens", 0))
    metrics.TOKENS.labels("output").inc(stats.get("output_tokens", 0))
    metrics.TOOL_CALLS.inc(stats["tool_calls"])
    extra = ""
    if MODE == "approve":
        allowed, reason, ns, name = actions.check_policy(finding)
        if allowed:
            pending[stats["investigation"]] = (ns, name, time.time() + PENDING_TTL)
            metrics.ACTIONS.labels("rollback", "proposed").inc()
            extra = (f"\nProposed: roll back deployment/{name} in {ns}. Approve within 15 minutes with:\n"
                     f"  POST /approve/{stats['investigation']}  (header X-Approve-Token)")
        else:
            extra = f"\nNo automatic action: {reason}."
    notify(format_finding(finding, stats, extra))


@app.get("/healthz")
def healthz():
    return {"ok": True, "mode": MODE}


@app.get("/metrics")
def prometheus_metrics():
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/alertmanager")
async def alertmanager(request: Request, background: BackgroundTasks):
    body = await request.json()
    firing = [a for a in body.get("alerts", []) if a.get("status") == "firing"]
    metrics.ALERTS.inc(len(firing))
    groups = group_alerts(firing)
    started = 0
    for g in groups:
        if recently_investigated(g["key"]):
            log.info(f"skip duplicate: {g['key'][1]} in {g['key'][0]} was investigated in the last {DEDUP_SECONDS // 60} min")
            continue
        background.add_task(run_group, describe_group(g))
        started += 1
    return {"alerts": len(firing), "incidents": len(groups), "investigations_started": started}


@app.post("/approve/{investigation_id}")
def approve(investigation_id: str, x_approve_token: str = Header(default="")):
    if MODE != "approve" or not APPROVE_TOKEN:
        raise HTTPException(403, "approvals are disabled in this mode")
    if not secrets.compare_digest(x_approve_token, APPROVE_TOKEN):
        raise HTTPException(401, "bad token")
    item = pending.pop(investigation_id, None)
    if not item or item[2] < time.time():
        raise HTTPException(404, "no pending action for this investigation, or it expired")
    ns, name, _ = item
    ok, detail = actions.rollback(ns, name, approved_by="approve-endpoint", investigation=investigation_id)
    metrics.ACTIONS.labels("rollback", "healthy" if ok else "unhealthy").inc()
    notify(f"Rollback of deployment/{name} in {ns} {'done and healthy' if ok else 'done but NOT healthy'}: {detail}")
    return {"ok": ok, "detail": detail}

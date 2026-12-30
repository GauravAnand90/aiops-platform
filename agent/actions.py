"""The only code that changes the cluster. The model recommends, policy decides, a human approves."""
import json
import os
import re
import subprocess
import time

AUDIT_FILE = os.environ.get("AUDIT_FILE", os.path.join(os.path.dirname(__file__), "audit.log"))
ACTION_NAMESPACES = {"shop"}
ROLLBACK_CATEGORIES = {"image_pull", "bad_deploy", "readiness_probe", "crash_loop"}
MIN_CONFIDENCE = 0.8
COOLDOWN_SECONDS = 1800


def audit(event, **kw):
    with open(AUDIT_FILE, "a") as f:
        f.write(json.dumps({"ts": round(time.time(), 3), "action": "rollback", "event": event, **kw}) + "\n")


def _kubectl(args, timeout=60):
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=timeout)


def parse_target(finding):
    obj = finding.get("affected_object", "")
    d = re.search(r"deployment/([a-z0-9-]+)", obj)
    n = re.search(r"namespace\s+([a-z0-9-]+)", obj)
    return (n.group(1), d.group(1)) if d and n else (None, None)


def _recent_rollback(ns, name):
    if not os.path.exists(AUDIT_FILE):
        return False
    cutoff = time.time() - COOLDOWN_SECONDS
    with open(AUDIT_FILE) as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if (e.get("action") == "rollback" and e.get("event") == "executed"
                    and e.get("target") == f"{ns}/{name}" and e["ts"] > cutoff):
                return True
    return False


def check_policy(finding):
    """Returns (allowed, reason, namespace, deployment). Anything unclear means no."""
    ns, name = parse_target(finding)
    if finding.get("escalate"):
        return False, "the finding was escalated to a human", ns, name
    if not name:
        return False, "the affected object is not a deployment I can identify", ns, name
    if ns not in ACTION_NAMESPACES:
        return False, f"actions are not allowed in namespace {ns}", ns, name
    category = finding.get("root_cause_category")
    if category not in ROLLBACK_CATEGORIES:
        return False, f"a rollback does not fix '{category}'", ns, name
    try:
        if float(finding.get("confidence", 0)) < MIN_CONFIDENCE:
            return False, "confidence is below 0.8", ns, name
    except (TypeError, ValueError):
        return False, "confidence is missing", ns, name
    history = _kubectl(["-n", ns, "rollout", "history", f"deployment/{name}"]).stdout
    revisions = [l for l in history.splitlines() if l.strip()[:1].isdigit()]
    if len(revisions) < 2:
        return False, "there is no previous revision to roll back to", ns, name
    if _recent_rollback(ns, name):
        return False, "this deployment was already rolled back in the last 30 minutes", ns, name
    return True, "ok", ns, name


def current_images(ns, name):
    return _kubectl(["-n", ns, "get", "deployment", name, "-o",
                     "jsonpath={.spec.template.spec.containers[*].image}"]).stdout


def rollback(ns, name, approved_by, investigation):
    before = current_images(ns, name)
    audit("executed", target=f"{ns}/{name}", approved_by=approved_by,
          investigation=investigation, image_before=before)
    r = _kubectl(["-n", ns, "rollout", "undo", f"deployment/{name}"])
    if r.returncode != 0:
        audit("failed", target=f"{ns}/{name}", error=r.stderr.strip())
        return False, r.stderr.strip()
    s = _kubectl(["-n", ns, "rollout", "status", f"deployment/{name}", "--timeout=120s"], timeout=150)
    after = current_images(ns, name)
    ok = s.returncode == 0
    audit("verified" if ok else "not_healthy", target=f"{ns}/{name}", image_after=after)
    return ok, f"{before} -> {after}"

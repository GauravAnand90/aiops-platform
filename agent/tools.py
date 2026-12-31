"""Read-only investigation tools. Every call is checked, trimmed and written to the audit log."""
import json
import os
import re
import subprocess
import time

import requests

PROM_URL = os.environ.get("PROM_URL", "http://localhost:9090")
ALLOWED_NAMESPACES = {"shop", "kube-system", "monitoring"}
ALLOWED_KINDS = {"pod", "deployment", "replicaset", "service", "configmap", "node"}
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
MAX_CHARS = 3000
SECRET_PATTERNS = [
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{16,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)(\s*[=:]\s*)\S+"), r"\1\2[REDACTED]"),
]


def redact(text):
    """Remove things that look like secrets before tool output reaches the model."""
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text
AUDIT_FILE = os.environ.get("AUDIT_FILE", os.path.join(os.path.dirname(__file__), "audit.log"))


def _trim(text):
    """Keep the start and the end. In kubectl describe, the Events are at the bottom."""
    if len(text) <= MAX_CHARS:
        return text
    half = MAX_CHARS // 2
    return text[:half] + f"\n...[{len(text) - MAX_CHARS} chars cut]...\n" + text[-half:]


def _check_ns(namespace):
    if namespace not in ALLOWED_NAMESPACES:
        raise ValueError(f"namespace '{namespace}' is not allowed")


def _check_name(name):
    if not NAME_RE.match(name):
        raise ValueError(f"invalid name '{name}'")


def _kubectl(args):
    r = subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        return f"kubectl error: {r.stderr.strip()}"
    return r.stdout


def list_pods(namespace):
    _check_ns(namespace)
    return _trim(_kubectl(["-n", namespace, "get", "pods", "-o", "wide"]))


def describe(kind, name, namespace):
    kind = kind.lower()
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"kind '{kind}' is not allowed")
    _check_ns(namespace)
    _check_name(name)
    return _trim(_kubectl(["-n", namespace, "describe", kind, name]))


def get_events(namespace):
    _check_ns(namespace)
    out = _kubectl(["-n", namespace, "get", "events", "--sort-by=.lastTimestamp"])
    lines = out.strip().splitlines()
    return _trim("\n".join(lines[:1] + lines[-25:]))


def get_logs(pod, namespace, previous=False, tail=50):
    _check_ns(namespace)
    _check_name(pod)
    tail = max(1, min(int(tail), 200))
    args = ["-n", namespace, "logs", pod, f"--tail={tail}", "--all-containers=true"]
    if previous:
        args.append("--previous")
    return _trim(_kubectl(args))


def rollout_history(deployment, namespace):
    _check_ns(namespace)
    _check_name(deployment)
    images = _kubectl(["-n", namespace, "get", "deployment", deployment, "-o",
                       "jsonpath={.spec.template.spec.containers[*].image}"])
    history = _kubectl(["-n", namespace, "rollout", "history", f"deployment/{deployment}"])
    return _trim(f"current images: {images}\n{history}")


def prom_query(query):
    r = requests.get(f"{PROM_URL}/api/v1/query", params={"query": query}, timeout=15)
    r.raise_for_status()
    result = r.json()["data"]["result"]
    lines = [f'{json.dumps(s["metric"], sort_keys=True)} = {s["value"][1]}' for s in result[:25]]
    return _trim("\n".join(lines) or "no data")


FUNCTIONS = {
    "list_pods": list_pods,
    "describe": describe,
    "get_events": get_events,
    "get_logs": get_logs,
    "rollout_history": rollout_history,
    "prom_query": prom_query,
}


def _spec(name, description, properties, required):
    return {"toolSpec": {"name": name, "description": description,
                         "inputSchema": {"json": {"type": "object", "properties": properties,
                                                  "required": required}}}}


NS = {"type": "string", "description": "Kubernetes namespace, e.g. shop"}

TOOL_SPECS = [
    _spec("list_pods", "List pods with status, restarts and node in a namespace.",
          {"namespace": NS}, ["namespace"]),
    _spec("describe", "kubectl describe one object. Shows conditions, probes, limits and recent events.",
          {"kind": {"type": "string", "enum": sorted(ALLOWED_KINDS)},
           "name": {"type": "string"}, "namespace": NS}, ["kind", "name", "namespace"]),
    _spec("get_events", "Most recent Kubernetes events in a namespace.", {"namespace": NS}, ["namespace"]),
    _spec("get_logs", "Last lines of a pod's logs. Set previous=true for the crashed container.",
          {"pod": {"type": "string"}, "namespace": NS,
           "previous": {"type": "boolean"}, "tail": {"type": "integer"}}, ["pod", "namespace"]),
    _spec("rollout_history", "Current images and rollout history of a deployment. Use to spot a bad recent change.",
          {"deployment": {"type": "string"}, "namespace": NS}, ["deployment", "namespace"]),
    _spec("prom_query", "Run a PromQL instant query, e.g. kube_pod_container_status_restarts_total{namespace=\"shop\"}.",
          {"query": {"type": "string"}}, ["query"]),
]


def run_tool(name, args, investigation_id):
    start = time.time()
    try:
        out = redact(FUNCTIONS[name](**args))
        ok = True
    except Exception as e:
        out, ok = f"error: {e}", False
    with open(AUDIT_FILE, "a") as f:
        f.write(json.dumps({"ts": round(start, 3), "investigation": investigation_id, "tool": name,
                            "input": args, "ok": ok, "output_chars": len(out),
                            "ms": int((time.time() - start) * 1000)}) + "\n")
    return out, ok

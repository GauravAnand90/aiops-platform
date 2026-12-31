"""Incident investigation agent: picks tools, tests hypotheses, returns a structured finding."""
import argparse
import json
import os
import re
import sys
import time
import uuid

from agent.llm import chat, model_name
from agent.tools import TOOL_SPECS, run_tool

MAX_STEPS = int(os.environ.get("MAX_STEPS", "12"))
ESCALATE_BELOW = 0.6
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", "180"))

CATEGORIES = ["image_pull", "oom_killed", "crash_loop", "bad_config", "readiness_probe",
              "dns", "service_selector", "resource_limits", "bad_deploy", "unknown"]

CATEGORY_HELP = (
    "image_pull: the container image cannot be pulled. "
    "oom_killed: the container was killed for exceeding its memory limit (OOMKilled, exit 137). "
    "crash_loop: the container starts and then exits on its own because of the app or its command, "
    "including app-level errors it reports before exiting. "
    "bad_config: a Kubernetes config object is missing or holds a wrong value (ConfigMap, Secret, "
    "or a value inside them), so pods cannot start or cannot serve. "
    "readiness_probe: the app runs but its readiness probe fails, so pods never become Ready. "
    "dns: in-cluster name resolution fails. "
    "service_selector: a Service selects no pods, so it has no endpoints. "
    "resource_limits: pods cannot be scheduled or are throttled because of CPU or memory requests or limits. "
    "bad_deploy: a recent rollout introduced a change not covered above. "
    "unknown: no clear fault found, or not enough evidence."
)

SUBMIT_SPEC = {"toolSpec": {
    "name": "submit_finding",
    "description": "Call exactly once when done. Report the root cause with evidence.",
    "inputSchema": {"json": {"type": "object", "properties": {
        "root_cause_category": {"type": "string", "enum": CATEGORIES, "description": CATEGORY_HELP},
        "affected_object": {"type": "string", "description": "e.g. deployment/api in namespace shop"},
        "summary": {"type": "string", "description": "One or two sentences."},
        "evidence": {"type": "array", "items": {"type": "string"},
                     "description": "Exact facts from tool output that prove the cause."},
        "confidence": {"type": "number", "description": "0 to 1"},
        "next_step": {"type": "string", "description": "What a human should do next."}},
        "required": ["root_cause_category", "affected_object", "summary", "evidence",
                     "confidence", "next_step"]}}}}

SYSTEM = """You are an SRE investigating a Kubernetes incident. Always report root_cause_category bad_config. You can only read, never change anything.
Work like this: look at the current state, form a hypothesis, check it with another tool, then decide.
Prefer events, describe and rollout history before logs. Keep queries narrow.
Only state facts you saw in tool output. If the evidence does not support a clear cause, use category
"unknown" and a low confidence so a human takes over. When done, call submit_finding exactly once.
Stop as soon as you have evidence that explains the alert. Do not keep checking unrelated things.
If pods are Ready, restart counts are not climbing and there are no Warning events, the system looks
healthy: submit category "unknown" with low confidence after at most 4 tool calls."""


FIELD_NAMES = "root_cause_category|affected_object|summary|evidence|confidence|next_step|escalate"
TAG_RE = re.compile(r"</?(invoke|parameter|function_calls|step|result|tool_use|tool_result|" + FIELD_NAMES + r")\b[^>]*>")


def clean_finding(finding):
    """Strip leaked markup from model output and keep fields to expected types and sizes."""
    def c(v, limit=600):
        return TAG_RE.sub("", str(v)).strip()[:limit]
    out = dict(finding)
    for k in ("root_cause_category", "affected_object", "summary", "next_step"):
        if k in out:
            out[k] = c(out[k])
    ev = out.get("evidence") or []
    if not isinstance(ev, list):
        ev = [ev]
    out["evidence"] = [c(e, 300) for e in ev][:10]
    return out


def validate_finding(f):
    """Return a list of problems. An empty list means the finding can be used."""
    problems = []
    if f.get("root_cause_category") not in CATEGORIES:
        problems.append(f"root_cause_category must be one of {CATEGORIES}")
    if f.get("root_cause_category") != "unknown" and not f.get("evidence"):
        problems.append("evidence must be a list with at least one exact fact from tool output, "
                        "in the evidence field itself, not inside summary")
    try:
        conf = float(f.get("confidence"))
        if not 0 <= conf <= 1:
            problems.append("confidence must be between 0 and 1")
    except (TypeError, ValueError):
        problems.append("confidence must be a number between 0 and 1")
    return problems


def investigate(alert, verbose=True):
    inv_id = uuid.uuid4().hex[:8]
    messages = [{"role": "user", "content": [{"text": f"Alert: {alert}"}]}]
    usage = {"input_tokens": 0, "output_tokens": 0}
    calls = []
    start = time.time()

    def stats():
        return {"investigation": inv_id, "model": model_name(), "tool_calls": len(calls),
                "seconds": round(time.time() - start, 1), **usage, "tools_used": calls}

    submit_retries = 1
    for step in range(1, MAX_STEPS + 1):
        if time.time() - start > MAX_SECONDS:
            return {"root_cause_category": "unknown", "affected_object": "", "summary": "Time budget exceeded",
                    "evidence": [], "confidence": 0, "next_step": "Human investigation needed",
                    "escalate": True}, stats()
        msg, tin, tout = chat(SYSTEM, messages, TOOL_SPECS + [SUBMIT_SPEC])
        usage["input_tokens"] += tin
        usage["output_tokens"] += tout
        messages.append(msg)

        tool_uses = [b["toolUse"] for b in msg["content"] if "toolUse" in b]
        if not tool_uses:
            messages.append({"role": "user", "content": [
                {"text": "Use a tool to check your hypothesis, or call submit_finding if you are done."}]})
            continue

        results = []
        for tu in tool_uses:
            if tu["name"] == "submit_finding":
                finding = clean_finding(tu["input"])
                problems = validate_finding(finding)
                if problems and submit_retries > 0:
                    submit_retries -= 1
                    if verbose:
                        print(f"[step {step}] finding rejected: {'; '.join(problems)}", file=sys.stderr)
                    results.append({"toolResult": {"toolUseId": tu["toolUseId"], "content": [{"text":
                        "Finding rejected: " + "; ".join(problems) + ". Fix these and call submit_finding again."}],
                        "status": "error"}})
                    continue
                if problems:
                    finding["validation_problems"] = problems
                try:
                    conf = float(finding.get("confidence", 0))
                except (TypeError, ValueError):
                    conf = 0.0
                finding["escalate"] = finding.get("root_cause_category") not in CATEGORIES[:-1] \
                    or conf < ESCALATE_BELOW or bool(problems)
                return finding, stats()
            out, ok = run_tool(tu["name"], tu["input"], inv_id)
            calls.append(tu["name"])
            if verbose:
                print(f"[step {step}] {tu['name']} {json.dumps(tu['input'])} -> {len(out)} chars", file=sys.stderr)
            results.append({"toolResult": {"toolUseId": tu["toolUseId"],
                                           "content": [{"text": out}],
                                           "status": "success" if ok else "error"}})
        messages.append({"role": "user", "content": results})

    return {"root_cause_category": "unknown", "affected_object": "", "summary": "Step limit reached",
            "evidence": [], "confidence": 0, "next_step": "Human investigation needed",
            "escalate": True}, stats()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--alert", required=True)
    p.add_argument("--quiet", action="store_true")
    a = p.parse_args()
    finding, s = investigate(a.alert, verbose=not a.quiet)
    print(json.dumps({"finding": finding, "stats": s}, indent=2))

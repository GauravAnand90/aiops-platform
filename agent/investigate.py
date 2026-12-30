"""Incident investigation agent: picks tools, tests hypotheses, returns a structured finding."""
import argparse
import json
import os
import sys
import time
import uuid

from agent.llm import chat, model_name
from agent.tools import TOOL_SPECS, run_tool

MAX_STEPS = int(os.environ.get("MAX_STEPS", "12"))
ESCALATE_BELOW = 0.6

CATEGORIES = ["image_pull", "oom_killed", "crash_loop", "bad_config", "readiness_probe",
              "dns", "resource_limits", "bad_deploy", "unknown"]

SUBMIT_SPEC = {"toolSpec": {
    "name": "submit_finding",
    "description": "Call exactly once when done. Report the root cause with evidence.",
    "inputSchema": {"json": {"type": "object", "properties": {
        "root_cause_category": {"type": "string", "enum": CATEGORIES},
        "affected_object": {"type": "string", "description": "e.g. deployment/api in namespace shop"},
        "summary": {"type": "string", "description": "One or two sentences."},
        "evidence": {"type": "array", "items": {"type": "string"},
                     "description": "Exact facts from tool output that prove the cause."},
        "confidence": {"type": "number", "description": "0 to 1"},
        "next_step": {"type": "string", "description": "What a human should do next."}},
        "required": ["root_cause_category", "affected_object", "summary", "evidence",
                     "confidence", "next_step"]}}}}

SYSTEM = """You are an SRE investigating a Kubernetes incident. You can only read, never change anything.
Work like this: look at the current state, form a hypothesis, check it with another tool, then decide.
Prefer events, describe and rollout history before logs. Keep queries narrow.
Only state facts you saw in tool output. If the evidence does not support a clear cause, use category
"unknown" and a low confidence so a human takes over. When done, call submit_finding exactly once."""


def investigate(alert, verbose=True):
    inv_id = uuid.uuid4().hex[:8]
    messages = [{"role": "user", "content": [{"text": f"Alert: {alert}"}]}]
    usage = {"input_tokens": 0, "output_tokens": 0}
    calls = []
    start = time.time()

    def stats():
        return {"investigation": inv_id, "model": model_name(), "tool_calls": len(calls),
                "seconds": round(time.time() - start, 1), **usage, "tools_used": calls}

    for step in range(1, MAX_STEPS + 1):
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
                finding = tu["input"]
                try:
                    conf = float(finding.get("confidence", 0))
                except (TypeError, ValueError):
                    conf = 0.0
                finding["escalate"] = finding.get("root_cause_category") not in CATEGORIES[:-1] \
                    or conf < ESCALATE_BELOW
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

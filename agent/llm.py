"""Model backends. The agent keeps messages in Bedrock Converse format; this file talks to Bedrock, Ollama or Anthropic."""
import json
import os
import time
import uuid

import requests

BACKEND = os.environ.get("LLM_BACKEND", "ollama")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
REGION = os.environ.get("AWS_REGION", "us-east-2")


def model_name():
    return {"ollama": f"ollama/{OLLAMA_MODEL}",
            "bedrock": f"bedrock/{BEDROCK_MODEL_ID}",
            "anthropic": f"anthropic/{ANTHROPIC_MODEL}"}[BACKEND]


def chat(system, messages, tools, max_tokens=1500):
    """Returns (assistant message in Converse format, input tokens, output tokens)."""
    if BACKEND == "bedrock":
        return _bedrock(system, messages, tools, max_tokens)
    if BACKEND == "anthropic":
        return _anthropic(system, messages, tools, max_tokens)
    return _ollama(system, messages, tools, max_tokens)


def _bedrock(system, messages, tools, max_tokens):
    import boto3
    client = boto3.client("bedrock-runtime", region_name=REGION)
    resp = client.converse(
        modelId=BEDROCK_MODEL_ID,
        system=[{"text": system}],
        messages=messages,
        toolConfig={"tools": tools},
        inferenceConfig={"maxTokens": max_tokens, "temperature": 0},
    )
    u = resp["usage"]
    return resp["output"]["message"], u["inputTokens"], u["outputTokens"]


def _anthropic(system, messages, tools, max_tokens):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("Set ANTHROPIC_API_KEY first")
    msgs = []
    for m in messages:
        blocks = []
        for b in m["content"]:
            if "text" in b and b["text"]:
                blocks.append({"type": "text", "text": b["text"]})
            elif "toolUse" in b:
                tu = b["toolUse"]
                blocks.append({"type": "tool_use", "id": tu["toolUseId"], "name": tu["name"], "input": tu["input"]})
            elif "toolResult" in b:
                tr = b["toolResult"]
                blocks.append({"type": "tool_result", "tool_use_id": tr["toolUseId"],
                               "content": "\n".join(c.get("text", "") for c in tr["content"]),
                               "is_error": tr.get("status") == "error"})
        if blocks:
            msgs.append({"role": m["role"], "content": blocks})
    body = {"model": ANTHROPIC_MODEL, "max_tokens": max_tokens, "temperature": 0, "system": system,
            "messages": msgs,
            "tools": [{"name": t["toolSpec"]["name"], "description": t["toolSpec"]["description"],
                       "input_schema": t["toolSpec"]["inputSchema"]["json"]} for t in tools]}
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    for attempt in range(5):
        r = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=body, timeout=120)
        if r.status_code == 400 and "temperature" in r.text and "temperature" in body:
            body.pop("temperature")
            continue
        if r.status_code in (429, 500, 529):
            time.sleep(2 ** attempt)
            continue
        if r.status_code != 200:
            raise RuntimeError(f"Anthropic API {r.status_code}: {r.text[:300]}")
        break
    else:
        raise RuntimeError("Anthropic API: gave up after retries")
    data = r.json()
    content = []
    for b in data["content"]:
        if b["type"] == "text" and b["text"]:
            content.append({"text": b["text"]})
        elif b["type"] == "tool_use":
            content.append({"toolUse": {"toolUseId": b["id"], "name": b["name"], "input": b["input"]}})
    if not content:
        content.append({"text": "(no output)"})
    u = data["usage"]
    return {"role": "assistant", "content": content}, u["input_tokens"], u["output_tokens"]


def _to_ollama(system, messages):
    out = [{"role": "system", "content": system}]
    names = {}
    for m in messages:
        texts, calls, results = [], [], []
        for b in m["content"]:
            if "text" in b:
                texts.append(b["text"])
            elif "toolUse" in b:
                tu = b["toolUse"]
                names[tu["toolUseId"]] = tu["name"]
                calls.append({"function": {"name": tu["name"], "arguments": tu["input"]}})
            elif "toolResult" in b:
                tr = b["toolResult"]
                results.append({"role": "tool", "tool_name": names.get(tr["toolUseId"], ""),
                                "content": "\n".join(c.get("text", "") for c in tr["content"])})
        if m["role"] == "assistant":
            msg = {"role": "assistant", "content": "\n".join(texts)}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        else:
            out.extend(results)
            if texts:
                out.append({"role": "user", "content": "\n".join(texts)})
    return out


def _ollama(system, messages, tools, max_tokens):
    tools_o = [{"type": "function", "function": {
        "name": t["toolSpec"]["name"],
        "description": t["toolSpec"]["description"],
        "parameters": t["toolSpec"]["inputSchema"]["json"]}} for t in tools]
    r = requests.post(f"{OLLAMA_URL}/api/chat", json={
        "model": OLLAMA_MODEL,
        "messages": _to_ollama(system, messages),
        "tools": tools_o,
        "stream": False,
        "options": {"temperature": 0, "num_ctx": 16384, "num_predict": max_tokens},
    }, timeout=300)
    r.raise_for_status()
    data = r.json()
    msg = data["message"]
    content = []
    if msg.get("content"):
        content.append({"text": msg["content"]})
    for c in msg.get("tool_calls") or []:
        args = c["function"].get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        content.append({"toolUse": {"toolUseId": uuid.uuid4().hex[:12],
                                    "name": c["function"]["name"], "input": args}})
    if not content:
        content.append({"text": ""})
    return {"role": "assistant", "content": content}, data.get("prompt_eval_count", 0), data.get("eval_count", 0)

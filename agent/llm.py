"""Model backends. The agent keeps messages in Bedrock Converse format; this file talks to Bedrock or Ollama."""
import json
import os
import uuid

import requests

BACKEND = os.environ.get("LLM_BACKEND", "ollama")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID")
REGION = os.environ.get("AWS_REGION", "us-east-2")


def model_name():
    return f"ollama/{OLLAMA_MODEL}" if BACKEND == "ollama" else f"bedrock/{BEDROCK_MODEL_ID}"


def chat(system, messages, tools, max_tokens=1500):
    """Returns (assistant message in Converse format, input tokens, output tokens)."""
    if BACKEND == "bedrock":
        return _bedrock(system, messages, tools, max_tokens)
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

"""Prometheus metrics for the agent itself."""
from prometheus_client import Counter, Histogram

ALERTS = Counter("aiops_alerts_received_total", "Firing alerts received from Alertmanager")
INVESTIGATIONS = Counter("aiops_investigations_total", "Investigations run", ["category", "escalated"])
INV_SECONDS = Histogram("aiops_investigation_seconds", "Time per investigation",
                        buckets=(5, 10, 20, 30, 60, 120, 180, 300))
TOKENS = Counter("aiops_llm_tokens_total", "LLM tokens used", ["direction"])
TOOL_CALLS = Counter("aiops_tool_calls_total", "Tool calls made by the agent")
ACTIONS = Counter("aiops_actions_total", "Actions proposed or taken", ["action", "result"])

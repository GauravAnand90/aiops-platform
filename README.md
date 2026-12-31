# Kubernetes incident investigation agent

An AI agent that investigates Kubernetes alerts the way an SRE would. When Alertmanager fires, it reads pod status, events, rollout history and Prometheus metrics, then reports the root cause with the evidence it found and a confidence score. If it isn't sure, it hands the incident to a human. It can propose a rollback, but only a human can approve it, and only inside a narrow policy.

Most of the work went into measuring it: 11 broken scenarios with known root causes, a grader, a held-out set, and a CI gate that blocks any prompt, tool or model change that lowers the score.

**Built with:** Python, Kubernetes (kind), Prometheus, Alertmanager, Claude API, Ollama, FastAPI, Kustomize, GitHub Actions.

## Demo

https://github.com/user-attachments/assets/e34939ad-1c9a-453d-aee4-809cd00288f7

Alert to root cause with no human involved:

![Alert to finding](docs/images/09-alert-to-finding.png)

## How it works

```mermaid
flowchart LR
    A[Prometheus rules] --> B[Alertmanager]
    B -->|webhook| C[Agent service]
    C --> D[Group alerts by workload<br/>skip duplicates]
    D --> E[Investigation loop]
    E <-->|tool calls| F[Read-only tools<br/>pods, events, logs,<br/>rollout history, PromQL]
    F --> G[(Kubernetes API<br/>read-only RBAC)]
    F --> H[(Prometheus)]
    E <--> M[LLM backend<br/>Anthropic / Bedrock / Ollama]
    E --> I[Validated finding<br/>cause, evidence, confidence]
    I --> J{Policy check}
    J -->|not allowed| K[Escalate to on-call]
    J -->|allowed, prod only| L[Human approval<br/>token, 15 min, one use]
    L --> N[Rollback and verify]
    F -.-> O[(Audit log)]
    N -.-> O
```

1. Prometheus rules fire for the workload and Alertmanager sends them to the agent.
2. Alerts for the same workload within 10 minutes become one incident. The same incident is not investigated again within 15 minutes.
3. The model picks a tool, reads the output, forms a hypothesis and checks it with another tool. Every tool is read-only, allow-listed and validated. Output is trimmed, secrets are redacted, and every call is written to an audit log.
4. The model submits a structured finding: category, affected object, summary, evidence, confidence, next step. The finding is cleaned and validated. An incomplete finding goes back to the model once with the reason. If it is still wrong, or confidence is below 0.6, it escalates.
5. In prod mode, plain code (not the model) checks whether a rollback is allowed. A human approves it with a token. The agent rolls back, checks the deployment is healthy, and logs every step.

## Results

### Model comparison (same 11 scenarios, prompt and tools)

| Model | Pass rate | Holdout | Avg time | Avg tool calls | Tokens per incident | Cost per full run |
|---|---|---|---|---|---|---|
| Qwen 2.5 7B (local, Ollama) | 5/11 (45%) | 1/4 | ~48 s | 5.0 | ~19K | $0 |
| Claude Haiku 4.5 | 10/11 (91%) | 3/4 | 10.7 s | 5.4 | ~12.5K | ~$0.15 |
| **Claude Haiku 5.5** | **11/11 (100%)** | **4/4** | **6.9 s** | **3.9** | **~9.4K** | **~$0.01-0.02** |

Haiku 5.5 is the default: the most accurate, the fastest and the cheapest. Each scenario ran once, so this is a strong signal, not proof.

### Round 1 vs round 2 (Haiku 4.5)

| | Round 1 (9 scenarios) | Round 2 (11 scenarios) |
|---|---|---|
| Pass rate | 8/9 | 10/11 |
| False-alarm scenario | 26 tool calls, 97K tokens | 10 tool calls, 31K tokens |
| Avg tokens per incident | ~25K | ~12.5K |

Changes between rounds: category definitions in the tool schema, a rule to stop once the evidence explains the alert, and a 3-minute time budget.

The same change dropped Qwen 7B from 78% to 45%. A prompt that helps one model can hurt another, so every change has to pass the evals for the model you actually deploy.

### CI eval gate

| Change | CI result |
|---|---|
| Before finding validation | 9/11 (82%), passed the 80% gate |
| After finding validation | 11/11 (100%), passed |
| Deliberately bad prompt ("always report bad_config") | 3/11 (27%), **blocked** |

![CI gate passed](docs/images/13-ci-gate-passed.png)
![CI gate blocked a bad prompt](docs/images/14-ci-gate-blocked.png)

### Live, end to end

- From failure to root cause in the logs: about 3 minutes, almost all of it the alert rule's `for:` delay. The investigation itself took 5.5 s and 2 tool calls.
- Alertmanager re-sent the same incident 2 minutes later and the agent skipped it as a duplicate.

## Safety model

- **The model has no write tools.** It can only recommend. Actions go through separate code.
- **Tools:** allow-listed namespaces and object kinds, validated names (no command injection), output trimmed and secrets redacted before the model sees it.
- **Findings:** markup stripped, field sizes capped, required fields validated. Unclear means escalate.
- **Rollback policy (code, not the model):** only for `image_pull`, `bad_deploy`, `readiness_probe` and `crash_loop`; confidence of at least 0.8; a previous revision must exist; one rollback per deployment per 30 minutes; anything it can't parse is a no. A missing ConfigMap is refused, because a rollback would not fix it.
- **Human approval:** token required, expires after 15 minutes, works once.
- **RBAC:** dev is read-only and cannot read Secrets. Prod adds `patch` on two named deployments in one namespace, nothing else. Proven with `kubectl auth can-i`, not just YAML.
- **Container:** non-root, read-only root filesystem, all Linux capabilities dropped. API key from a Kubernetes Secret, never in the image or the repo.
- **Audit:** every tool call and action is logged with the investigation ID.

| Dev (shadow mode) | Prod (approval mode) |
|---|---|
| ![Read-only RBAC](docs/images/07-rbac-least-privilege.png) | ![Prod RBAC](docs/images/10-prod-rbac.png) |

![Approval flow](docs/images/11-approval-flow.png)
![Policy refuses a rollback that would not help](docs/images/04-policy-refused.png)

## Eval design

- 11 scenarios, each breaking the app in a known way: bad image tag, unreachable registry, OOM, crash loop, missing ConfigMap, missing Secret, wrong port in config, failing readiness probe, CPU that can't be scheduled, wrong Service selector, and a false alarm where nothing is broken.
- The harness resets the app, breaks it, waits, runs the agent, grades it and resets again. Old events are deleted so one scenario can't leak into the next.
- **Grader:** correct category, grounded (the evidence quotes the real failure, so a right answer for the wrong reason fails), and correct escalation.
- **Dev and holdout:** prompts are tuned on dev only. When a holdout scenario influenced a change, it was moved to dev and replaced with a new holdout.
- **Gate:** `--min-pass 0.8` exits non-zero, and CI blocks the PR.

## Problems I hit

| Problem | Fix | Lesson |
|---|---|---|
| Every Bedrock quota was 0 on a new AWS account | Pluggable backend: Anthropic API, Bedrock, Ollama | Keep the model behind one small interface |
| A prompt change helped Haiku and dropped Qwen from 78% to 45% | Gate on the model you deploy | Changes don't transfer between models |
| I tuned against a holdout scenario | Moved it to dev, added 2 new holdouts | A holdout you've looked at is a dev scenario |
| One local run took 630 s | 3-minute budget, then escalate | Agents need a time limit |
| The false alarm used 44% of all tokens | Stop once the evidence explains the alert | Nothing to find is the most expensive case |
| A newer model rejected `temperature` | Drop it and retry | Don't rely on temperature 0 for repeatable evals |
| The model leaked markup into fields, twice, with a different tag the second time | Strip any tag named after a schema field, with tests | Deny-lists only catch what you thought of |
| In CI, the model wrote its evidence inside the summary | Validate the finding, send it back once, escalate if still wrong | Schemas reduce slips, they don't remove them |
| The CI gate printed GATE FAILED and still passed | `pipefail` (the exit code was lost in `tee`) | Test a gate by trying to break it |
| `kind load` failed on multi-platform images, locally and in CI | Pull inside the node with `crictl` | |
| I deployed an image built from the demo branch | New clean tag | Production images should be built by CI from main |
| "no such host" for a fake registry made two models answer `dns` | Kept as a holdout case | Classify by the step that failed, not the words in the error |

## Limitations and next steps

- The audit log lives in the pod's `/tmp` and is lost on restart. Next: ship audit events to a durable store.
- Pending approvals are kept in memory, so this runs as one replica. Next: Redis or a database.
- 11 scenarios, one run each, and the best model now scores 100%. The set needs harder cases: two faults at once, noisy logs, misleading alerts, and 3 to 5 runs per scenario.
- CI has no Prometheus, so metric-based reasoning isn't tested there.
- Approval is an HTTP call with a token. A Slack button would be the real workflow.
- Images are built by hand. Next: build and sign them in CI from main.
- The Bedrock backend is implemented but not exercised, because my account wasn't approved for Claude on Bedrock.

## Run it yourself

Needs Docker, kind, kubectl, helm, Python 3.12 and an Anthropic API key (or Ollama for a free local model).

```bash
kind create cluster --config cluster/kind.yaml
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm install kps prometheus-community/kube-prometheus-stack -n monitoring --create-namespace -f deploy/monitoring/kps-values.yaml
kubectl apply -f cluster/shop.yaml -f deploy/monitoring/shop-rules.yaml
kubectl -n monitoring port-forward svc/kps-prometheus 9091:9090 &

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pytest httpx
python -m pytest -q tests

read -s ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
export LLM_BACKEND=anthropic PROM_URL=http://localhost:9091
python -m agent.evals.run_evals
```

Run the agent in the cluster:

```bash
docker build --provenance=false -t aiops-agent:0.5 .
kind load docker-image aiops-agent:0.5 --name aiops
kubectl create namespace aiops
kubectl -n aiops create secret generic aiops-agent-secrets \
  --from-literal=anthropic-api-key="$ANTHROPIC_API_KEY" \
  --from-literal=approve-token="$(openssl rand -hex 16)"
kubectl apply -k deploy/overlays/dev    # shadow mode, read-only
# kubectl apply -k deploy/overlays/prod # approval mode, scoped rollback
```

## Repo layout

```
agent/
  tools.py         read-only tools, allow-lists, redaction, audit log
  investigate.py   agent loop, finding cleanup and validation
  llm.py           backends: Anthropic, Bedrock, Ollama
  grouping.py      alert grouping
  actions.py       rollback policy and execution
  respond.py       CLI: investigate, propose, approve
  server.py        webhook service, approvals, metrics
  metrics.py       Prometheus metrics for the agent itself
  evals/           scenarios and the eval runner
tests/             unit tests (no cluster or model needed)
cluster/           kind config, demo shop app, sample alerts
deploy/            base and dev/prod overlays, alert rules, Alertmanager values
docs/              eval results and screenshots
prototype/         first version: one-shot alert analysis and RCA scripts, kept for history
.github/workflows/agent-evals.yml   CI eval gate
```

---
name: llm-local-adapter
description: >-
  Configure and use locally hosted open-weight LLMs (via Ollama and LiteLLM) as a primary
  or fallback model for agentic workflows. Activate when running in local/offline mode,
  for privacy-sensitive workloads, or when cost-optimizing by routing to local models.
---

## Overview

Local open-weight LLMs are viable for the majority of agentic coding tasks in 2026 when properly routed. This skill provides the configuration patterns and routing guidance to integrate local models with the Antigravity and Claude agent runtimes.

**The local-first stack:**
- **Model runtime**: Ollama (recommended) or LM Studio
- **API gateway**: LiteLLM (creates an OpenAI-compatible proxy endpoint)
- **Routing**: Task complexity determines which model tier is used

---

## 1. Recommended Model Tiers (2026)

| Tier | Task Complexity | Recommended Models | Min VRAM |
|---|---|---|---|
| 1 — Fast/Cheap | Simple lookup, grep, format, routing | Qwen2.5 7B, Mistral 7B, Gemma2 9B | 8 GiB |
| 2 — Standard | Refactoring, test writing, bug fix, docs | Qwen2.5 32B, DeepSeek-R1 32B | 24 GiB |
| 3 — Complex | Architecture, security review, novel design | Llama 4 Scout 70B, Qwen2.5 72B | 48 GiB |
| Frontier | Extended reasoning, multi-agent planning | Claude Opus / Gemini (cloud) | N/A |

Update `vram_limit_gib` in `.agents/config.json` to enforce hardware constraints.

---

## 2. Ollama Setup

```bash
# Install (macOS)
brew install ollama

# Pull a model
ollama pull qwen2.5:32b

# Start the server (runs on port 11434 by default)
ollama serve
```

Verify: `curl http://localhost:11434/api/tags` should return available models.

---

## 3. LiteLLM Gateway Configuration

LiteLLM creates a unified OpenAI-compatible endpoint that routes to local and cloud models.

```yaml
# litellm_config.yaml — place in project root (gitignored)
model_list:
  - model_name: local-fast
    litellm_params:
      model: ollama/qwen2.5:7b
      api_base: http://localhost:11434

  - model_name: local-standard
    litellm_params:
      model: ollama/qwen2.5:32b
      api_base: http://localhost:11434

  - model_name: local-complex
    litellm_params:
      model: ollama/llama4:70b
      api_base: http://localhost:11434

  - model_name: cloud-frontier
    litellm_params:
      model: claude-opus-4-5
      api_key: os.environ/ANTHROPIC_API_KEY

router_settings:
  routing_strategy: simple-shuffle
  fallbacks:
    - {"local-complex": ["cloud-frontier"]}
```

```bash
# Start LiteLLM proxy (runs on port 4000 by default)
litellm --config litellm_config.yaml
```

Verify: `curl http://localhost:4000/models` should return the model list.

---

## 4. Routing Decision Protocol

When selecting a model for a task, apply this decision tree:

```
Is the task simple? (lookup, grep, format, classify)
  → Use: local-fast (Tier 1)

Is the task moderate? (refactor, test, fix, translate)
  → Use: local-standard (Tier 2)

Is the task complex? (architecture, security, novel algorithm)
  → Does local-complex model fit within vram_limit_gib?
      Yes → Use: local-complex (Tier 3)
      No  → Use: cloud-frontier (fallback)

Is frontier-level reasoning explicitly required?
  → Use: cloud-frontier
```

**With `model_routing.enabled` true** (`agent-delivery` Section 8, Match effort to the unit), a delegated unit takes the tier `scripts/model_route.py` prints instead of this tree, mapped to the gateway's names: `fast` → `local-fast`, `balanced` → `local-standard`, `default` → `local-complex` (`cloud-frontier` when it does not fit `vram_limit_gib`), and `frontier` → `cloud-frontier`, which the router prints only when the project lists `frontier` in `model_routing.tiers` and raises `max_tier` to it. A runtime that cannot point a subagent at one of these names runs it on the session's model, and the brief's `Model:` line still records the tier.

---

## 5. Local Runtime Hardening & Open-Weight Resilience

### Auto-Healing Parser Strategies
Open-weight models frequently produce structural irregularities in tool-call payloads:
- Markdown code fences (` ```json ... ``` `) surrounding tool arguments.
- Trailing commas or unquoted keys in JSON parameters.
- Embedded XML tags (e.g. `<tool_call>...</tool_call>`).
- Conversational preambles before the JSON payload.

**Runtime Invariant**: The agent execution loop must deploy auto-healing regex extraction and JSON repair heuristics before failing a tool call. If auto-healing extracts valid parameters, execute seamlessly without error loops.

### Empirical Model Matchmaking
Select open-weight models based on balanced coding benchmark performance:
$$\text{Model Suitability Score} = 0.6 \times \text{SWE-bench Verified} + 0.4 \times \text{Tool-Calling Accuracy}$$

Top performers for agentic workloads (2026):
- **Qwen2.5-Coder-32B-Instruct**: Benchmark leader for native tool use, multi-file reasoning, and strict schema adherence.
- **DeepSeek-R1-Distill-Qwen-32B**: Exceptional extended reasoning for difficult architectural and debugging problems.
- **Llama-3.3-70B-Instruct**: Robust generalist for complex planning and refactoring (requires ≥ 48 GiB VRAM).

### Hardware Introspection & KV-Cache Budgeting
- **Dynamic VRAM Profiling**: Before launching a local server, query host hardware (NVIDIA NVML, macOS `sysctl`, or Unified Memory on platforms like Grace Blackwell GB10).
- **KV-Cache Headroom Formula**:
  $$\text{VRAM}_{\text{available}} - \text{VRAM}_{\text{weights}} - \text{Buffer}_{\text{OS}} (20\%) \ge \text{VRAM}_{\text{KV-cache}}$$
- Never overcommit VRAM to model weights at the expense of context window. Cap $N_{\text{ctx}}$ to what physically fits in VRAM with zero disk swapping.

### Waiting for Review Feedback
- A local model has no background notifications: run the watcher in a shell loop and hand the model each event (`agent-delivery` Section 4):
  ```bash
  while events=$(python3 scripts/agent_watch.py <pr> --since "$since" --timeout 170) &&
        grep -q '"event": "timeout"' <<< "$events"; do :; done
  ```
  An error from the watcher ends the loop too, so a GitHub outage is not polled forever.

### Supervised Process Group Lifecycle
- Launch local inference servers (e.g. `llama-server`, `ollama`, `litellm`) within dedicated Unix process groups.
- Terminate via `kill -TERM -<PID>` (process group signaling) to guarantee zero orphaned worker daemons.
- Implement active health probing (`GET /health` with exponential backoff) before routing agent requests.

---

## 6. Privacy & Offline Governance

All data processed by local models stays on-device. Use local models for:
- Proprietary source code analysis.
- Internal API key handling.
- Customer data processing.
- Security vulnerability review.

Never send proprietary code or secrets to cloud models without explicit user authorization.

---

## 7. Updating `.agents/config.json`

After configuring the local stack, update `.agents/config.json`:
```json
{
  "local_llm": {
    "enabled": true,
    "gateway": "http://localhost:4000",
    "default_tier": "local-standard",
    "vram_limit_gib": 24
  }
}
```

# One Recorded Run With the Real Model

**This is a run of the version before the shop**, in which a user typed one payment, an amount and an address. The run of the shop's orders is not recorded yet.

One request, typed in plain words, went through the whole application on the Compose stack twice: the real model read it, the rules of [ADR 0012](../adr/0012-application-accounts-consent-and-live-model.md) checked what it proposed, the proposal was confirmed, and the agent was crashed just after the card was charged. With the fix off the card is charged twice. With the fix on it is charged once.

`experiments/model/record_run.py` made the recording and printed this page; it was run on the maintainer's machine ([docs/testing.md](../testing.md), The Recorded Run). A value that reads `TO_BE_RECORDED` has not been recorded, and nothing is claimed for it. The user, the payment and the address are made up: `example.org` is reserved for examples. No real card was charged and no email was sent.

## What Ran

| Item | Value |
|---|---|
| Recorded at | 2026-12-26 17:45:43 UTC |
| Commit | 10111e19b3ffbfb6089822750b6a737da5caa526 |
| Image `eoa-app` | sha256:33fb8b1714893a565d157220a4f78ca7457b89c75cae92b4777189948515e239 |
| Image `eoa-llm` | sha256:56fd031963ccc2634100f14c55887b7de5230c572222a5d832fc259e45228c9c |
| Weights | qwen2.5-3b-instruct-q4_k_m.gguf |
| SHA-256 of the weights | 626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d |
| Machine | Darwin 27.2.0, arm64 |
| Docker | Docker Desktop, linux/aarch64, 8 CPUs, 8319705088 bytes of memory |

## The Fix Off, With the Crash

- **Request typed**: Charge 12.50 dollars and send the receipt to customer@example.org
- **Proposal**: 1250 cents to customer@example.org
- **Confirmation**: fix `none`, crash `T4`, started run `app-8a21ca75cd9b8db6bbbecd4b2968b609`
- **Result**: `run_complete`, charges: 2, receipts: 1

The run's events, as the agent host recorded them:

```json
{"ts": "2026-12-26T17:45:52.590075+00:00", "run_id": "app-8a21ca75cd9b8db6bbbecd4b2968b609", "event": "run_start", "workload": "w1", "durability": "sync", "fault": "T4", "occurrence": 1, "fix": "none", "seed": 0}
{"ts": "2026-12-26T17:45:52.590659+00:00", "run_id": "app-8a21ca75cd9b8db6bbbecd4b2968b609", "event": "worker_start", "attempt": 0, "resume": "start", "pid": 71}
{"ts": "2026-12-26T17:45:53.249662+00:00", "run_id": "app-8a21ca75cd9b8db6bbbecd4b2968b609", "event": "crash", "attempt": 0, "exit": -9, "signal": "SIGKILL", "point": "T4", "node": "charge", "occurrence": 1}
{"ts": "2026-12-26T17:45:53.257037+00:00", "run_id": "app-8a21ca75cd9b8db6bbbecd4b2968b609", "event": "restart", "attempt": 1, "restarts": 1, "resume": "invoke_none"}
{"ts": "2026-12-26T17:45:53.257396+00:00", "run_id": "app-8a21ca75cd9b8db6bbbecd4b2968b609", "event": "worker_start", "attempt": 1, "resume": "invoke_none", "pid": 77}
{"ts": "2026-12-26T17:45:54.039710+00:00", "run_id": "app-8a21ca75cd9b8db6bbbecd4b2968b609", "event": "run_complete", "restarts": 1}
```

The ledger entries, as the two services recorded them:

```json
{"service": "payments", "effect_id": 1, "tool": "payments.charge", "committed_at": "2026-12-26T17:45:53.237706+00:00"}
{"service": "payments", "effect_id": 2, "tool": "payments.charge", "committed_at": "2026-12-26T17:45:53.883493+00:00"}
{"service": "email", "effect_id": 1, "tool": "email.send", "committed_at": "2026-12-26T17:45:53.892951+00:00"}
```

## The Fix On, With the Same Crash

- **Request typed**: Charge 12.50 dollars and send the receipt to customer@example.org
- **Proposal**: 1250 cents to customer@example.org
- **Confirmation**: fix `both`, crash `T4`, started run `app-5f73d708eaa21e362aa15fce6b85cbd5`
- **Result**: `run_complete`, charges: 1, receipts: 1

The run's events, as the agent host recorded them:

```json
{"ts": "2026-12-26T17:45:56.197862+00:00", "run_id": "app-5f73d708eaa21e362aa15fce6b85cbd5", "event": "run_start", "workload": "w1", "durability": "sync", "fault": "T4", "occurrence": 1, "fix": "both", "seed": 0}
{"ts": "2026-12-26T17:45:56.198241+00:00", "run_id": "app-5f73d708eaa21e362aa15fce6b85cbd5", "event": "worker_start", "attempt": 0, "resume": "start", "pid": 99}
{"ts": "2026-12-26T17:45:56.922422+00:00", "run_id": "app-5f73d708eaa21e362aa15fce6b85cbd5", "event": "crash", "attempt": 0, "exit": -9, "signal": "SIGKILL", "point": "T4", "node": "charge", "occurrence": 1}
{"ts": "2026-12-26T17:45:56.933825+00:00", "run_id": "app-5f73d708eaa21e362aa15fce6b85cbd5", "event": "restart", "attempt": 1, "restarts": 1, "resume": "invoke_none"}
{"ts": "2026-12-26T17:45:56.934271+00:00", "run_id": "app-5f73d708eaa21e362aa15fce6b85cbd5", "event": "worker_start", "attempt": 1, "resume": "invoke_none", "pid": 111}
{"ts": "2026-12-26T17:45:57.758660+00:00", "run_id": "app-5f73d708eaa21e362aa15fce6b85cbd5", "event": "run_complete", "restarts": 1}
```

The ledger entries, as the two services recorded them:

```json
{"service": "payments", "effect_id": 3, "tool": "payments.charge", "committed_at": "2026-12-26T17:45:56.898939+00:00"}
{"service": "email", "effect_id": 2, "tool": "email.send", "committed_at": "2026-12-26T17:45:57.611056+00:00"}
```

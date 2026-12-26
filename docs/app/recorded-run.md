# One Recorded Run With the Real Model

One request, typed in plain words, went through the whole application on the Compose stack twice: the real model read it, the rules of [ADR 0012](../adr/0012-application-accounts-consent-and-live-model.md) checked what it proposed, the proposal was confirmed, and the agent was crashed just after the card was charged. With the fix off the card is charged twice. With the fix on it is charged once.

`experiments/model/record_run.py` made the recording and printed this page; it was run on the maintainer's machine ([docs/testing.md](../testing.md), The Recorded Run). A value that reads `TO_BE_RECORDED` has not been recorded, and nothing is claimed for it. The user, the payment and the address are made up: `example.org` is reserved for examples. No real card was charged and no email was sent.

## What Ran

| Item | Value |
|---|---|
| Recorded at | TO_BE_RECORDED |
| Commit | TO_BE_RECORDED |
| Image `eoa-app` | TO_BE_RECORDED |
| Image `eoa-llm` | TO_BE_RECORDED |
| Weights | TO_BE_RECORDED |
| SHA-256 of the weights | TO_BE_RECORDED |
| Machine | TO_BE_RECORDED |
| Docker | TO_BE_RECORDED |

## The Fix Off, With the Crash

- **Request typed**: TO_BE_RECORDED
- **Proposal**: TO_BE_RECORDED
- **Confirmation**: TO_BE_RECORDED
- **Result**: TO_BE_RECORDED

The run's events, as the agent host recorded them:

```json
TO_BE_RECORDED
```

The ledger entries, as the two services recorded them:

```json
TO_BE_RECORDED
```

## The Fix On, With the Same Crash

- **Request typed**: TO_BE_RECORDED
- **Proposal**: TO_BE_RECORDED
- **Confirmation**: TO_BE_RECORDED
- **Result**: TO_BE_RECORDED

The run's events, as the agent host recorded them:

```json
TO_BE_RECORDED
```

The ledger entries, as the two services recorded them:

```json
TO_BE_RECORDED
```

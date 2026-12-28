# One Recorded Run With the Real Model

One order, typed in plain words, went through the whole shop four times. Each time the language model read the text, the server priced the basket and stored the order, and the agent paid it. Each time one failure was chosen: the agent crashes just after the payment, or the payment's reply is lost. Each failure was chosen once with the fix off and once with the fix on.

With the fix off the card should be charged twice, and with the fix on once. The table of the results says what happened.

`experiments/model/record_run.py` made the recording and printed this page; it was run on the maintainer's machine ([docs/testing.md](../testing.md), The Recorded Run). The user, the order and the address are made up: `example.org` is reserved for examples. No real card was charged and no email was sent.

## The Order

- **Typed to the assistant**: I'd like 3 medium roast and one travel mug
- **The basket it made of it**: 3 x Orchard Medium Roast, 1 x Comet Travel Mug
- **The price, from the shop's catalogue**: $64.50
- **Where the receipt goes**: customer@example.org

The assistant read the text again for each of the four orders, and made this basket each time.

## The Four Results

| Failure | Fix | Charges | Charged in all | Receipts | As expected |
|---|---|---|---|---|---|
| The agent crashes just after the payment | Off | 2 | $129.00 | 1 | yes |
| The agent crashes just after the payment | On | 1 | $64.50 | 1 | yes |
| The payment's reply is lost | Off | 2 | $129.00 | 1 | yes |
| The payment's reply is lost | On | 1 | $64.50 | 1 | yes |

The last row does not prove that a reply was lost: with the fix on, the records are the same whether or not the reply was really lost. Its step says what was chosen.

The operations page counts them together: 4 orders and 6 charges. The orders cost $258.00, and $387.00 was charged.

## The Agent Crashes Just After the Payment

These are the steps that the operations page shows. The times are in UTC. A step that is worked out has no time of its own, because no record says when it happened.

### Crash, With the Fix Off

| Time | What happened |
|---|---|
| 10:05:45.491 | The order was confirmed and its run was recorded. |
| 10:05:46.262 | The card was charged. |
| 10:05:46.292 | The agent crashed just after the payment. |
| 10:05:46.301 | The agent was started again. |
| 10:05:47.374 | The card was charged again for the same order. |
| 10:05:47.394 | The receipt was sent. |
| 10:05:47.494 | The order was completed. |

### Crash, With the Fix On

| Time | What happened |
|---|---|
| 10:05:49.315 | The order was confirmed and its run was recorded. |
| 10:05:50.420 | The card was charged. |
| 10:05:50.442 | The agent crashed just after the payment. |
| 10:05:50.474 | The agent was started again. |
| worked out from the other steps | The agent found the result of the payment in its own record and did not pay again. |
| 10:05:51.077 | The receipt was sent. |
| 10:05:51.213 | The order was completed. |

## The Payment's Reply Is Lost

### Lost Reply, With the Fix Off

| Time | What happened |
|---|---|
| 10:05:53.157 | The order was confirmed and its run was recorded. |
| 10:05:54.108 | The card was charged. |
| worked out from the other steps | The payment service's answer was lost, as chosen for this order, so the agent did not know that it had paid. |
| 10:05:54.179 | The card was charged again for the same order. |
| 10:05:54.213 | The receipt was sent. |
| 10:05:54.337 | The order was completed. |

### Lost Reply, With the Fix On

| Time | What happened |
|---|---|
| 10:05:56.875 | The order was confirmed and its run was recorded. |
| 10:05:57.809 | The card was charged. |
| worked out from the other steps | The payment service's answer was lost, as chosen for this order, so the agent did not know that it had paid. |
| worked out from the other steps | The agent asked the payment service, found the earlier payment and did not pay again. |
| 10:05:57.897 | The receipt was sent. |
| 10:05:57.989 | The order was completed. |

## What Ran

| Item | Value |
|---|---|
| Recorded at | 2026-12-28 10:05:41 UTC |
| Commit | 44287e6e2f13fa51107cdd48cd17fae13eff78e9 |
| Model | qwen2.5-3b-instruct-q4_k_m.gguf |
| SHA-256 of the model's file | 626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d |
| Image `eoa-app` | sha256:007b2ed19d13fa7dfd122e9a5df20977be7090df40fbe8c67dd647a1c8cce637 |
| Image `eoa-llm` | sha256:56fd031963ccc2634100f14c55887b7de5230c572222a5d832fc259e45228c9c |
| Machine | Darwin 27.2.0, arm64 |
| Docker | Docker Desktop, linux/aarch64, 8 CPUs, 8319705088 bytes of memory |

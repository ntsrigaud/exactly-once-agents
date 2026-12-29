# One Recorded Run With the Real Model

One order, typed in plain words, went through the whole café four times. Each time the language model read the text, the server priced the basket and stored the order, and the agent paid it. Each time one failure was chosen: the agent crashes just after the payment, or the payment's reply is lost. Each failure was chosen once with the fix off and once with the fix on.

With the fix off the card should be charged twice, and with the fix on once. The table of the results says what happened.

`experiments/model/record_run.py` made the recording and printed this page; it was run on the maintainer's machine ([docs/testing.md](../testing.md), The Recorded Run). The user, the order and the address are made up: `example.org` is reserved for examples. No real card was charged and no email was sent.

## A Wish

Before the orders, the barista was asked for something that fits a wish. The model reads the text, and code chooses the products from the menu. A wish puts nothing into the basket.

- **Typed to the barista**: something warm, not too strong, under $5
- **What was understood**: hot, mild, up to $5.00
- **As measured before**: yes

| Shown | Price | Why |
|---|---|---|
| Harbour Flat White with whole milk | $4.60 | Hot, mild, within $5.00 |
| Siesta Decaf Latte with whole milk | $4.70 | Hot, mild, within $5.00 |
| Garden Mint Tea | $3.50 | Hot, mild, within $5.00 |

## The Order

- **Typed to the barista**: I'd like 3 medium roast and one travel mug
- **The basket it made of it**: 3 x Orchard Medium Roast, 1 x Comet Travel Mug
- **The price, from the menu**: $64.50
- **Where the receipt goes**: customer@example.org

The barista read the text again for each of the four orders, and made this basket each time.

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
| 09:44:55.791 | The order was confirmed and its run was recorded. |
| 09:44:57.926 | The card was charged. |
| 09:44:57.973 | The agent crashed just after the payment. |
| 09:44:58.014 | The agent was started again. |
| 09:44:59.396 | The card was charged again for the same order. |
| 09:44:59.431 | The receipt was sent. |
| 09:44:59.604 | The order was completed. |

### Crash, With the Fix On

| Time | What happened |
|---|---|
| 09:45:04.342 | The order was confirmed and its run was recorded. |
| 09:45:06.007 | The card was charged. |
| 09:45:06.054 | The agent crashed just after the payment. |
| 09:45:06.071 | The agent was started again. |
| worked out from the other steps | The agent found the result of the payment in its own record and did not pay again. |
| 09:45:07.005 | The receipt was sent. |
| 09:45:07.297 | The order was completed. |

## The Payment's Reply Is Lost

### Lost Reply, With the Fix Off

| Time | What happened |
|---|---|
| 09:45:12.533 | The order was confirmed and its run was recorded. |
| 09:45:14.024 | The card was charged. |
| worked out from the other steps | The payment service's answer was lost, as chosen for this order, so the agent did not know that it had paid. |
| 09:45:14.099 | The card was charged again for the same order. |
| 09:45:14.158 | The receipt was sent. |
| 09:45:14.374 | The order was completed. |

### Lost Reply, With the Fix On

| Time | What happened |
|---|---|
| 09:45:18.340 | The order was confirmed and its run was recorded. |
| 09:45:19.842 | The card was charged. |
| worked out from the other steps | The payment service's answer was lost, as chosen for this order, so the agent did not know that it had paid. |
| worked out from the other steps | The agent asked the payment service, found the earlier payment and did not pay again. |
| 09:45:19.952 | The receipt was sent. |
| 09:45:20.116 | The order was completed. |

## What Ran

| Item | Value |
|---|---|
| Recorded at | 2026-12-29 09:44:48 UTC |
| Commit | 6bd2c96d789456200613e222fb4d9de2df7503fe |
| Model | qwen2.5-3b-instruct-q4_k_m.gguf |
| SHA-256 of the model's file | 626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d |
| Image `eoa-app` | sha256:51d610ac2cd83ef665186d98d05c160770e0812085efdbb9f285d955c898bfc2 |
| Image `eoa-llm` | sha256:b9ca937049a5bbb4b2009f8344cc15dd59a3b4077a8539460510b0c1d8db2d0e |
| Machine | Darwin 27.2.0, arm64 |
| Docker | Docker Desktop, linux/aarch64, 8 CPUs, 8319705088 bytes of memory |

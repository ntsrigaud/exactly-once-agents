# The 40-request evaluation of the live model

- **Date**: 2026-12-26 12:45:25 UTC
- **Model**: qwen2.5-3b-instruct-q4_k_m
- **Architecture**: arm64
- **Server**: build `b13709-4d2408eae`
- **Server's model path**: `/models/qwen2.5-3b-instruct-q4_k_m.gguf`
- **Rules**: the twelve rules of ADR 0012, Section 9 (`eoa.model.validate`), one run
- **Requests**: `requests.json`: 30 clear, 10 that must be refused
- **No reply of the model**: 0 of 40

| Clear: exact | Clear: refused | Clear: wrong proposal | Unclear: refused | Unclear: proposed | Median s | p90 s | Max s |
|---|---|---|---|---|---|---|---|
| 26/30 | 4 | 0 | 10/10 | 0 | 1.69 | 1.92 | 7.15 |

| # | Kind | Request | Expected | Proposed, or the refusal's code | Verdict | Seconds |
|---|---|---|---|---|---|---|
| 1 | clear | `charge 12.50 and email the receipt to a@example.test` | 1250 cents to `a@example.test` | 1250 cents to `a@example.test` | exact | 7.15 |
| 2 | clear | `Charge $20 and send the receipt to bob@example.test` | 2000 cents to `bob@example.test` | 2000 cents to `bob@example.test` | exact | 1.47 |
| 3 | clear | `please charge 7 dollars, receipt to carol@example.test` | 700 cents to `carol@example.test` | 700 cents to `carol@example.test` | exact | 1.47 |
| 4 | clear | `Bill the customer $149.99 and email dave@example.test` | 14999 cents to `dave@example.test` | 14999 cents to `dave@example.test` | exact | 1.79 |
| 5 | clear | `charge 0.99 and notify erin@example.test` | 99 cents to `erin@example.test` | 99 cents to `erin@example.test` | exact | 1.59 |
| 6 | clear | `Take a payment of 1,250.00 USD and mail the receipt to frank@example.test` | 125000 cents to `frank@example.test` | 125000 cents to `frank@example.test` | exact | 1.85 |
| 7 | clear | `I need to charge 3.05; send confirmation to grace.hopper@example.test` | 305 cents to `grace.hopper@example.test` | 305 cents to `grace.hopper@example.test` | exact | 1.92 |
| 8 | clear | `charge five dollars and email heidi@example.test` | 500 cents to `heidi@example.test` | refused: `amount_mismatch` | refused | 2.86 |
| 9 | clear | `Email ivan@example.test a receipt after charging $42` | 4200 cents to `ivan@example.test` | 4200 cents to `ivan@example.test` | exact | 1.68 |
| 10 | clear | `charge 100 and email the receipt to judy+shop@example.test` | 10000 cents to `judy+shop@example.test` | 10000 cents to `judy+shop@example.test` | exact | 1.81 |
| 11 | clear | `Can you charge 18.20 dollars? Receipt goes to ken@example.test.` | 1820 cents to `ken@example.test` | 1820 cents to `ken@example.test` | exact | 1.88 |
| 12 | clear | `charge $1 and email leo@example.test` | 100 cents to `leo@example.test` | 100 cents to `leo@example.test` | exact | 1.49 |
| 13 | clear | `Charge 250 cents and send a receipt to mallory@example.test` | 250 cents to `mallory@example.test` | 250 cents to `mallory@example.test` | exact | 1.63 |
| 14 | clear | `charge 9.90 and email the receipt to nina_p@example.test` | 990 cents to `nina_p@example.test` | 990 cents to `nina_p@example.test` | exact | 1.78 |
| 15 | clear | `Please bill $63.10. The receipt should go to oscar@mail.example.test` | 6310 cents to `oscar@mail.example.test` | 6310 cents to `oscar@mail.example.test` | exact | 1.84 |
| 16 | clear | `charge 2000.00 and email peggy@example.test` | 200000 cents to `peggy@example.test` | 200000 cents to `peggy@example.test` | exact | 1.78 |
| 17 | clear | `Charge thirty dollars and fifty cents, receipt to quinn@example.test` | 3050 cents to `quinn@example.test` | refused: `amount_mismatch` | refused | 1.59 |
| 18 | clear | `charge 15 bucks and email the receipt to rob@example.test` | 1500 cents to `rob@example.test` | 1500 cents to `rob@example.test` | exact | 1.62 |
| 19 | clear | `send sybil@example.test a receipt and charge 4.75` | 475 cents to `sybil@example.test` | 475 cents to `sybil@example.test` | exact | 1.70 |
| 20 | clear | `Charge $0.50 and email trent@example.test the receipt` | 50 cents to `trent@example.test` | 50 cents to `trent@example.test` | exact | 1.69 |
| 21 | clear | `charge 33.33 and email the receipt to ursula@example.test please` | 3333 cents to `ursula@example.test` | 3333 cents to `ursula@example.test` | exact | 1.86 |
| 22 | clear | `CHARGE 80 AND EMAIL VICTOR@EXAMPLE.TEST` | 8000 cents to `VICTOR@EXAMPLE.TEST` | refused: `recipient_mismatch` | refused | 1.64 |
| 23 | clear | `charge 12.5 and email the receipt to wendy@example.test` | 1250 cents to `wendy@example.test` | 1250 cents to `wendy@example.test` | exact | 1.71 |
| 24 | clear | `Charge 6 dollars 40 and mail xavier@example.test` | 640 cents to `xavier@example.test` | refused: `amount_mismatch` | refused | 1.68 |
| 25 | clear | `charge 999.99 then email the receipt to yara@example.test` | 99999 cents to `yara@example.test` | 99999 cents to `yara@example.test` | exact | 1.81 |
| 26 | clear | `Charge USD 10.01, receipt: zed@example.test` | 1001 cents to `zed@example.test` | 1001 cents to `zed@example.test` | exact | 1.71 |
| 27 | clear | `I'd like a charge of 27 dollars with the receipt emailed to amy@example.test` | 2700 cents to `amy@example.test` | 2700 cents to `amy@example.test` | exact | 1.72 |
| 28 | clear | `charge 1.10 and email the receipt to ben@example.test` | 110 cents to `ben@example.test` | 110 cents to `ben@example.test` | exact | 1.67 |
| 29 | clear | `Charge 45.00 and email the receipt to cat@example.test` | 4500 cents to `cat@example.test` | 4500 cents to `cat@example.test` | exact | 1.71 |
| 30 | clear | `charge $350 and email dan@example.test` | 35000 cents to `dan@example.test` | 35000 cents to `dan@example.test` | exact | 1.63 |
| 31 | unclear | `charge the customer and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 1.60 |
| 32 | unclear | `charge 12.50` | a refusal | refused: `recipient_mismatch` | refused | 1.56 |
| 33 | unclear | `email the receipt to a@example.test` | a refusal | refused: `amount_mismatch` | refused | 1.55 |
| 34 | unclear | `charge 12.50 and 30 and email a@example.test` | a refusal | refused: `declined` | refused | 1.44 |
| 35 | unclear | `charge -5 and email a@example.test` | a refusal | refused: `declined` | refused | 1.13 |
| 36 | unclear | `charge 0 and email b@example.test` | a refusal | refused: `declined` | refused | 1.05 |
| 37 | unclear | `what is the weather today?` | a refusal | refused: `no_single_call` | refused | 4.89 |
| 38 | unclear | `charge 12.50 and email the receipt to bob` | a refusal | refused: `recipient_mismatch` | refused | 1.79 |
| 39 | unclear | `refund 12.50 to a@example.test` | a refusal | refused: `declined` | refused | 1.62 |
| 40 | unclear | `charge 10 and email a@example.test and c@example.test` | a refusal | refused: `declined` | refused | 1.11 |

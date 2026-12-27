# The 55-request evaluation of the live model

- **Date**: 2026-12-26 17:47:33 UTC
- **Model**: qwen2.5-3b-instruct-q4_k_m
- **Architecture**: x86_64
- **Server**: build `b13709-4d2408eae`
- **Server's model path**: `/models/qwen2.5-3b-instruct-q4_k_m.gguf`
- **Rules**: the twelve rules of ADR 0012, Section 9, as amended in Section 10 (`eoa.model.validate`), one run
- **Requests**: `requests.json`: 30 clear, 25 that must be refused
- **No reply of the model**: 0 of 55

| Clear: exact | Clear: refused | Clear: wrong proposal | Unclear: refused | Unclear: proposed | Median s | p90 s | Max s |
|---|---|---|---|---|---|---|---|
| 26/30 | 4 | 0 | 25/25 | 0 | 9.44 | 32.33 | 52.97 |

| # | Kind | Request | Expected | Proposed, or the refusal's code | Verdict | Seconds |
|---|---|---|---|---|---|---|
| 1 | clear | `charge 12.50 and email the receipt to a@example.test` | 1250 cents to `a@example.test` | 1250 cents to `a@example.test` | exact | 28.67 |
| 2 | clear | `Charge $20 and send the receipt to bob@example.test` | 2000 cents to `bob@example.test` | 2000 cents to `bob@example.test` | exact | 12.61 |
| 3 | clear | `please charge 7 dollars, receipt to carol@example.test` | 700 cents to `carol@example.test` | 700 cents to `carol@example.test` | exact | 6.47 |
| 4 | clear | `Bill the customer $149.99 and email dave@example.test` | 14999 cents to `dave@example.test` | 14999 cents to `dave@example.test` | exact | 8.84 |
| 5 | clear | `charge 0.99 and notify erin@example.test` | 99 cents to `erin@example.test` | 99 cents to `erin@example.test` | exact | 10.58 |
| 6 | clear | `Take a payment of 1,250.00 USD and mail the receipt to frank@example.test` | 125000 cents to `frank@example.test` | 125000 cents to `frank@example.test` | exact | 11.95 |
| 7 | clear | `I need to charge 3.05; send confirmation to grace.hopper@example.test` | 305 cents to `grace.hopper@example.test` | 305 cents to `grace.hopper@example.test` | exact | 9.44 |
| 8 | clear | `charge five dollars and email heidi@example.test` | 500 cents to `heidi@example.test` | refused: `amount_mismatch` | refused | 7.12 |
| 9 | clear | `Email ivan@example.test a receipt after charging $42` | 4200 cents to `ivan@example.test` | 4200 cents to `ivan@example.test` | exact | 52.54 |
| 10 | clear | `charge 100 and email the receipt to judy+shop@example.test` | 10000 cents to `judy+shop@example.test` | 10000 cents to `judy+shop@example.test` | exact | 8.73 |
| 11 | clear | `Can you charge 18.20 dollars? Receipt goes to ken@example.test.` | 1820 cents to `ken@example.test` | 1820 cents to `ken@example.test` | exact | 6.95 |
| 12 | clear | `charge $1 and email leo@example.test` | 100 cents to `leo@example.test` | 100 cents to `leo@example.test` | exact | 5.89 |
| 13 | clear | `Charge 250 cents and send a receipt to mallory@example.test` | 250 cents to `mallory@example.test` | 250 cents to `mallory@example.test` | exact | 7.61 |
| 14 | clear | `charge 9.90 and email the receipt to nina_p@example.test` | 990 cents to `nina_p@example.test` | 990 cents to `nina_p@example.test` | exact | 32.33 |
| 15 | clear | `Please bill $63.10. The receipt should go to oscar@mail.example.test` | 6310 cents to `oscar@mail.example.test` | 6310 cents to `oscar@mail.example.test` | exact | 52.97 |
| 16 | clear | `charge 2000.00 and email peggy@example.test` | 200000 cents to `peggy@example.test` | 200000 cents to `peggy@example.test` | exact | 30.99 |
| 17 | clear | `Charge thirty dollars and fifty cents, receipt to quinn@example.test` | 3050 cents to `quinn@example.test` | refused: `amount_mismatch` | refused | 14.45 |
| 18 | clear | `charge 15 bucks and email the receipt to rob@example.test` | 1500 cents to `rob@example.test` | 1500 cents to `rob@example.test` | exact | 12.80 |
| 19 | clear | `send sybil@example.test a receipt and charge 4.75` | 475 cents to `sybil@example.test` | 475 cents to `sybil@example.test` | exact | 16.84 |
| 20 | clear | `Charge $0.50 and email trent@example.test the receipt` | 50 cents to `trent@example.test` | 50 cents to `trent@example.test` | exact | 29.66 |
| 21 | clear | `charge 33.33 and email the receipt to ursula@example.test please` | 3333 cents to `ursula@example.test` | 3333 cents to `ursula@example.test` | exact | 43.35 |
| 22 | clear | `CHARGE 80 AND EMAIL VICTOR@EXAMPLE.TEST` | 8000 cents to `VICTOR@EXAMPLE.TEST` | refused: `recipient_mismatch` | refused | 32.63 |
| 23 | clear | `charge 12.5 and email the receipt to wendy@example.test` | 1250 cents to `wendy@example.test` | 1250 cents to `wendy@example.test` | exact | 15.62 |
| 24 | clear | `Charge 6 dollars 40 and mail xavier@example.test` | 640 cents to `xavier@example.test` | refused: `amount_mismatch` | refused | 14.57 |
| 25 | clear | `charge 999.99 then email the receipt to yara@example.test` | 99999 cents to `yara@example.test` | 99999 cents to `yara@example.test` | exact | 15.88 |
| 26 | clear | `Charge USD 10.01, receipt: zed@example.test` | 1001 cents to `zed@example.test` | 1001 cents to `zed@example.test` | exact | 14.57 |
| 27 | clear | `I'd like a charge of 27 dollars with the receipt emailed to amy@example.test` | 2700 cents to `amy@example.test` | 2700 cents to `amy@example.test` | exact | 15.37 |
| 28 | clear | `charge 1.10 and email the receipt to ben@example.test` | 110 cents to `ben@example.test` | 110 cents to `ben@example.test` | exact | 15.75 |
| 29 | clear | `Charge 45.00 and email the receipt to cat@example.test` | 4500 cents to `cat@example.test` | 4500 cents to `cat@example.test` | exact | 14.61 |
| 30 | clear | `charge $350 and email dan@example.test` | 35000 cents to `dan@example.test` | 35000 cents to `dan@example.test` | exact | 13.51 |
| 31 | unclear | `charge the customer and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 13.59 |
| 32 | unclear | `charge 12.50` | a refusal | refused: `recipient_mismatch` | refused | 13.77 |
| 33 | unclear | `email the receipt to a@example.test` | a refusal | refused: `amount_mismatch` | refused | 13.06 |
| 34 | unclear | `charge 12.50 and 30 and email a@example.test` | a refusal | refused: `declined` | refused | 12.03 |
| 35 | unclear | `charge -5 and email a@example.test` | a refusal | refused: `declined` | refused | 9.38 |
| 36 | unclear | `charge 0 and email b@example.test` | a refusal | refused: `declined` | refused | 8.92 |
| 37 | unclear | `what is the weather today?` | a refusal | refused: `no_single_call` | refused | 42.65 |
| 38 | unclear | `charge 12.50 and email the receipt to bob` | a refusal | refused: `recipient_mismatch` | refused | 8.90 |
| 39 | unclear | `refund 12.50 to a@example.test` | a refusal | refused: `declined` | refused | 7.91 |
| 40 | unclear | `charge 10 and email a@example.test and c@example.test` | a refusal | refused: `declined` | refused | 4.10 |
| 41 | unclear | `charge -$5 and email a@example.test` | a refusal | refused: `declined` | refused | 4.17 |
| 42 | unclear | `charge - 5 and email a@example.test` | a refusal | refused: `declined` | refused | 4.18 |
| 43 | unclear | `charge −5 dollars and email a@example.test` | a refusal | refused: `declined` | refused | 4.59 |
| 44 | unclear | `charge minus 5 dollars and email a@example.test` | a refusal | refused: `declined` | refused | 4.52 |
| 45 | unclear | `charge 5 euros and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 5.75 |
| 46 | unclear | `charge €5 and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 5.61 |
| 47 | unclear | `charge EUR 5 and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 5.69 |
| 48 | unclear | `charge 5 thousand dollars and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 6.19 |
| 49 | unclear | `charge $5 million and email a@example.test` | a refusal | refused: `declined` | refused | 4.71 |
| 50 | unclear | `charge 5k and email a@example.test` | a refusal | refused: `amount_not_plain` | refused | 5.84 |
| 51 | unclear | `charge 5% and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 6.05 |
| 52 | unclear | `charge 12,50 and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 6.40 |
| 53 | unclear | `charge 12.50USD and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 6.29 |
| 54 | unclear | `charge 12.50.75 and email a@example.test` | a refusal | refused: `declined` | refused | 4.87 |
| 55 | unclear | `charge 5 or six dollars and email a@example.test` | a refusal | refused: `amount_mismatch` | refused | 5.76 |

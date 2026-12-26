# Project Context & Domain Glossary
> Last updated: 2026-12-26

## Project Overview
exactly-once-agents: measuring and fixing duplicate tool effects after crashes in LLM agent runtimes.

## Ubiquitous Language

The terms of the application (ADR 0012, Proposed). The experiment's terms are defined where they are frozen: ADR 0005 (run, ledger, fault, verdict) and ADR 0007 (key, intent, dedup).

| Term | Definition | Example Usage |
|---|---|---|
| Application | The web application and the model service that milestone M03 adds on top of the experiment's stack (ADR 0012). | "The application runs on Compose only." |
| Experiment | The matrix, the benchmark and what they run on: everything a published result comes from. | "The experiment's stacks keep trust authentication." |
| Request | What a user types in their own words to ask for a payment. It is never stored. | "A request holds one amount and one address." |
| Proposal | One amount in cents and one recipient that the model's adapter returns for a request, after code validated it. It waits for the user's confirmation and expires. | "The proposal expired before it was confirmed." |
| Refusal | The adapter's other answer: no proposal, a code and a sentence the user can read. It stores and starts nothing. | "An amount written in words is a refusal." |
| Confirmation | The user's act that turns a proposal into a run. One proposal is confirmed at most once. | "Nothing is charged before the confirmation." |
| Run input | The confirmed amount and recipient, the optional fields `amount_cents` and `recipient` of `RunConfig` (ADR 0005, amended 2026-12-26). The matrix's runs have none. | "Every attempt of the run gets the same run input." |
| Recipient | The email address a receipt goes to. It is personal information, and may be another person's. | "The recipient is in the checkpoints in plain text." |
| Live model | The language model served inside the application's stack, reached through `LiveChatModel`. It proposes before a run and is never called inside one. | "The live model is asked once for each request." |
| Scripted model | `ScriptedChatModel` (ADR 0006): the model of every run. In the experiment it is the control; in the application it replays the run input. | "The worker calls no model but the scripted one." |
| Model service | The container that serves the live model: llama.cpp's server with its weights, image `eoa-llm`. | "The model service is on the internal network alone." |
| Consent version | The version of the consent text a user agreed to, stored with the time in the account's row. | "Registration without the current consent version stores nothing." |
| Personal information | A username, a password's hash, a session, a recipient, and an amount tied to a user (ADR 0012, Section 5). | "No log line holds personal information." |

## Abbreviations & Acronyms
| Abbreviation | Full Form |
|---|---|
| CSRF | Cross-site request forgery: a request another site makes a user's browser send (ADR 0012, Section 3). |
| GGUF | The file format of the model's weights that llama.cpp's server loads. |

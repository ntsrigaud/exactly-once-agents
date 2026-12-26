# The Course Guide, Traced

The course's Term Project Guide (`docs/Announcement01-TermPorjectGuide.pdf`, four slides, issued 2026-12-24) states four requirements of a project and seven items to submit. This table gives each one the ticket that meets it and, once that ticket has merged, the files, tests and documents that show it.

**State on 2026-12-26** (ticket 5.1, #165): the rows and their tickets are written; the design they refer to is [ADR 0012](./adr/0012-application-accounts-consent-and-live-model.md), which is Proposed. A cell that reads **NOT YET FILLED** is one this sprint has not filled: nothing is claimed for it. Ticket #170 fills the cells from what merged in Sprint 5 (#171), and a test then pins that every file and test the table names exists. The rows of milestone M04 are filled by its tickets, #18 to #23.

## The Guide's Framing (slide 2)

| What the guide says | Where the project stands |
|---|---|
| "a term project on a distributed application that combine AI" | Requirements R1 and R2 below |
| "Can use any distributed computing frameworks or tools", "any technique for communication between nodes" | LangGraph on a Postgres checkpointer; HTTP between the services (ADRs 0001 and 0005) |
| "Can use Virtual Machine (VM) or Docker (container) to build a virtual environment for testing" | Docker: one image under Compose and under the all-in-one launcher (ADR 0009) |
| "Due date: Dec. 31, 2026" | Milestone M04, the submission |

## Project Requirements (slide 3)

| # | Requirement, in the guide's words | Ticket | Design | Files, tests and documents |
|---|---|---|---|---|
| R1 | "Must involve the coordination between multiple entities over the networks. (i.e. a distributed application)" | Built by milestones M01 and M02, the experiment's stack; extended by #169 with the web application and the model service | ADRs 0005 and 0007; ADR 0012, Sections 1 and 2 | **NOT YET FILLED** (#170): the agent host, the two tool services, Postgres and the fix protocol exist and are tested, but this table names no file or test before #170 checks each one |
| R2 | "Must use AI in the application. Can be on any aspect such as intelligent search, intelligent data processing, smart scheduling, intelligent data analytics, machine learning, ..." | #168 (the model service and its adapter), #169 (the request path that uses it), #166 (the run takes what the model proposed and the user confirmed) | ADR 0012, Sections 2 and 9; ADR 0006, amended 2026-12-26 | **NOT YET FILLED** (#170) |
| R3 | "If it is a single user application (eg. personal health, …), then must include some form of identity check before serving. If it is a multi-user application, then must include user registration and username/password protection." The application is multi-user, so the second sentence applies | #167 (registration, the password's hash, sessions, ownership of runs), #169 (the pages for registration and login) | ADR 0012, Section 3 | **NOT YET FILLED** (#170) |
| R4 | "Must have user consent before collecting any personal information. Must protect personal information against accidental or malicious disclosure." | #167 (consent before anything is stored, ownership, deletion, logs, Postgres authentication), #169 (the consent page; the loopback port; values shown as text), #168 (no request leaves the host: the model is served inside the stack) | ADR 0012, Sections 4 to 8 | **NOT YET FILLED** (#170): this row will name every place personal information is stored, the test that shows its deletion, and what is not protected (#170, AC2) |

## Items to Submit (slide 4)

| # | Item, in the guide's words | Ticket | What it will be | Files, tests and documents |
|---|---|---|---|---|
| S1 | "Program files" | #166, #167, #168 and #169 for the application; #19 for the bundle that holds them | The repository's source at the release, `src/`, `docker/`, `deploy/` and the `Makefile` | **NOT YET FILLED** (#170 for the application's files; #19 for the bundle) |
| S2 | "Data files" | #18 (the frozen results and the figures); #168 (the 40 requests of the model's evaluation and its recorded table) | The matrix's results, the benchmark's and the model evaluation's | **NOT YET FILLED** (#18, #170) |
| S3 | "Any other resources needed to run your project" | #19 (the reproduction bundle and the image release), #168 (the model service's image, built from pins, with its weights), #169 (the one command that starts the application), #23 (the public repository and image) | The images and the commands that start the experiment and the application on a Linux machine with Docker | **NOT YET FILLED** (#19, #23, #170) |
| S4 | "Test cases and results" | #166 to #169 (each ticket's tests); #170 (one recorded end-to-end run with the real model); #18 (the frozen results); #22 (the clean-room check of the bundle) | The unit, property and integration suites with CI's runs of them, the recorded run, and the matrix's results | **NOT YET FILLED** (#170, #18, #22) |
| S5 | "Readme (or any other supplementary docs)" | #169 and #170 (`README.md`: the application and how to start it); #19 (the grader's instructions) | `README.md`, `docs/testing.md`, the ADRs under `docs/adr/`, and this table | **NOT YET FILLED** (#170, #19) |
| S6 | "Analysis/design documentation and final report (in PDF)" | #20 (the project report, written and built) | The report as a PDF; the ADRs are its design record | **NOT YET FILLED** (#20) |
| S7 | "Demo video (≤ 10 min) about the goal(s)," | #21 (the demonstration video, scripted and recorded); #169 gives it the crash demonstration on the page | A video of at most 10 minutes | **NOT YET FILLED** (#21) |

The guide's slide 4 ends with two instructions that are no items: "Submit all items on e-Learning." and "Due date: Dec 31, 2026". Both are the maintainer's steps at the end of M04; no ticket of an agent makes the submission.

## What No Ticket Covers Yet

- No ticket says on which architecture the model's 40-request evaluation is run (#168, AC5). The spike of 2026-12-26 ran on aarch64 only, and ADR 0012, Section 9, lists what it did not measure; the application is first started on the MacBook, which builds amd64.
- A row is filled only from what has merged. Until #170, this table shows which ticket is answerable for each row, and no more.

# 0008: Statistics: 30 Runs per Cell, Wilson 95% Intervals, What Counts as a Duplicate, Cross-Architecture Comparison

**Date**: 2026-12-22
**Status**: Accepted
**Amended**: 2026-12-23 (ticket 4a.3, #97): exit status 70 for an error of the checker itself, and three more kinds of input refused with status 2 (Sections 1 and 4)
**Amended**: 2026-12-24 (ticket 4b.1, #117): a correction of the amendment of 2026-12-23: a failure to write the checker's output ends with status 2, and input nested too deeply was refused before ticket 4a.3 too (Section 4)

## Context

The matrix answers RQ1 to RQ3 with rates: in how many runs of a cell (workload × durability × fix × fault, plan Section 4.5) did the agent repeat an effect, lose one, or end believing something the ledgers contradict. Plan Section 6.5 assigns this ADR the rules behind those rates: the number of runs per cell, the interval, what counts as a duplicate, and how two architectures are compared. Ticket 3.1 (#11) implements them in `eoa.checker`, and every later result (the baseline matrix of Sprint 3, the fix's matrix of Sprint 4, the report) is read through them, so changing one after results exist would change what the results mean.

Constraints this decision works within:

- ADR 0005 froze the verdict's six fields (`duplicates`, `missing`, `belief_mismatch`, `restarts`, `recovery_ms`, `run_ms`) and the run directory, in one sentence each; it did not say how a duplicate is counted per tool or what "the final state says done but the ledgers disagree" compares. Its run directory held no file with the agent's state; ticket 3.1 amends it with `state.json`.
- The checker needs no judgement (plan Section 4.1, rule 5): each workload declares its expected multiset of effects, and W1's is `eoa.workloads.w1.EXPECTED_EFFECTS`, one `payments.charge` and one `email.send`.
- Runs are deterministic (ADR 0006: the scripted model; plan Section 4.1, rule 4: a fault fires at an exact point), so the runs of one cell are expected to agree with each other, and most cells to show 0 of 30 or 30 of 30.
- The checker is pure logic tested natively (plan Section 4.1, rule 3): it imports no psycopg and reads a run from its run directory alone.
- The harness may reply `run_failed` for a run (ADR 0005, Section 4): a worker past its timeout, or the restart limit.

## Decision

We will judge each run and summarise each cell by the following rules, which `eoa.checker` implements and its unit tests pin.

### 1. The verdict of one run

`python -m eoa.checker verdict <run_dir>` reads `config.json`, `ledger.csv`, `state.json` and `events.jsonl` and writes `verdict.json` (ADR 0005, Sections 5 and 6):

- **Duplicates and missing effects.** The expected multiset is the workload's own (`eoa.workloads.w1.EXPECTED_EFFECTS` for W1, read from the workload, never copied). Per tool, `duplicates` counts the run's ledger rows beyond the expected count, and `missing` counts the expected effects with no row; the verdict sums each over the tools. Two charges and no email are therefore 1 duplicate and 1 missing: a surplus of one tool never offsets a shortfall of another. A ledger row of a tool the workload does not expect has an expected count of 0, so it is a duplicate.
- **Belief mismatch.** `belief_mismatch` is true when `state.json` has `done` true and, for some tool, the effect ids the state holds differ from the `effect_id`s of the run's ledger rows of that tool. For W1 the state holds `charge_id` for `payments.charge` and `email_id` for `email.send`, at most one id each. The ids are compared per tool, because each service numbers its own rows. With `done` false or absent the agent claims nothing, so `belief_mismatch` is false whatever the ledgers hold. A T4 duplicate is therefore also a belief mismatch: the agent believes it charged once and holds the second charge's id, while the ledger shows two charges.
- **A row of an unexpected tool.** A ledger row of a tool the workload does not expect is a duplicate only, never a belief mismatch. This was decided by the maintainer on 2026-12-22 (PR #92): a belief mismatch compares the effect ids the state holds for a tool, and the state holds none for a tool the workload never expected, so there is nothing to compare. A run with `done` true, its one charge and its one email in the state and the ledgers, and one `payments.refund` row therefore has `duplicates` 1 and `belief_mismatch` false. So "a duplicate is also a belief mismatch" holds for a duplicate of an expected tool, as at T4, and not for every duplicate.
- **Restarts and times.** `restarts` is the number of `restart` events in `events.jsonl`. `run_ms` runs from the `run_start` event to the run's end, its `run_complete` or `run_failed` event. `recovery_ms` runs from the first `crash` event to that end, and is `null` for a run without a crash; T3 fires in the service and crashes no worker, so a T3 run has none.
- **A failed run is judged.** A run that ended with `run_failed` gets a verdict like any other, from whatever its ledgers and its state hold.
- **A run that cannot be judged fails the command.** The checker stops with exit status 2 and a reason that names the file, and writes no verdict from a guess, for a file that is missing, empty, not UTF-8, or not the JSON or CSV it should be (a row with a value too few or too many included), and for every value the harness never writes:
  - `config.json`: not a `RunConfig`; a `run_id` that is not the name of its run directory (a copied directory); a workload the checker does not know.
  - `ledger.csv`: not the frozen header; a row of another run; an `effect_id` that is not a positive decimal integer as the ledger writes it (`7`, at most 18 digits: `-7`, `+7`, ` 7`, `07`, `0_7` and `0` are refused); the same `effect_id` twice for one tool, since a service numbers each of its rows once and a row exported twice would otherwise count as a duplicate effect.
  - `state.json`: not a JSON object; a `done` that is not true or false; an effect id that is not an integer (a `null` included: a key is present only when the state holds it, ADR 0005, Section 5).
  - `events.jsonl`: a line that is not a JSON object; an event of another run, as for a ledger row; an `event` that is not one of ADR 0005's names; a `ts` that is not an ISO 8601 timestamp with its UTC offset; no start or no end; an end before the start, or a crash after the end.
- **Status 2, never 1, for input that cannot be read.** Exit status 1 is `compare`'s "a difference was printed" (Section 4) and means nothing else in any command. Damaged input ends `verdict`, `aggregate` and `compare` alike with exit status 2, never 1 and never a traceback, so that a workflow step reading the status cannot take a damaged artifact for a difference between the architectures.

### 2. 30 runs per cell and the Wilson 95% interval

Each cell is run 30 times (plan Section 4.5): 30 runs per cell, for every cell of every matrix. Each rate of a cell, k runs with an outcome out of its n runs, is reported with its Wilson 95% interval, the Wilson score interval with z = 1.96:

$$
\frac{\hat{p} + \frac{z^2}{2n} \pm z \sqrt{\frac{\hat{p}(1-\hat{p})}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}, \qquad \hat{p} = \frac{k}{n}
$$

The lower bound of k = 0 is exactly 0 and the upper bound of k = n exactly 1. Why this interval: the cells are expected to sit at the extremes, and there the normal approximation (the Wald interval) collapses to a single point, [0, 0] for 0 of 30, which would claim a certainty 30 runs cannot give. The Wilson interval is never empty and never leaves [0, 1]: 0 of 30 gives [0, 0.1135] and 30 of 30 gives [0.8865, 1]. That is the reading H2 states (plan Section 3.2): no duplicate in 30 runs still allows a true rate of up to about 11%. With 30 runs the interval of a cell without a duplicate, [0, 0.1135], and that of a cell that always duplicates, [0.8865, 1], are far apart, and a matrix still runs within the runtime budget of plan Section 4.5; more runs per cell would tighten the bound and lengthen every matrix. The report states the bound next to every zero, never the zero alone.

### 3. The aggregate, and the headline metric

`python -m eoa.checker aggregate <runs> <out.csv>` writes one row per cell, in the order of the axes, from the run directories directly under `<runs>`:

| Columns | Meaning |
|---|---|
| `workload`, `durability`, `fix`, `fault` | The cell, from each run's `config.json` |
| `runs` | The cell's run count, n |
| `failed_runs` | The runs whose events hold `run_failed` |
| `duplicate_runs`, `duplicate_low`, `duplicate_high` | The runs with `duplicates` of at least 1, and the Wilson 95% bounds of their rate |
| `missing_runs`, `missing_low`, `missing_high` | The runs with `missing` of at least 1, and the bounds |
| `belief_mismatch_runs`, `belief_mismatch_low`, `belief_mismatch_high` | The runs with `belief_mismatch` true, and the bounds |
| `duplicates`, `duplicates_per_run` | The cell's duplicates in all, and their mean over `runs` |
| `recovery_ms_median`, `recovery_ms_max` | Over the runs that crashed; empty when none did |
| `run_ms_median`, `run_ms_max` | Over all the cell's runs |

The duplicate-run rate is the headline metric: `duplicate_runs` over `runs`, with its interval. It counts runs, not effects, because the question of RQ1 is whether a run repeats an effect at all, and a run is the independent unit the interval assumes; `duplicates_per_run` then says how many, and the missing-effect and belief-mismatch rates are reported beside it with the same interval.

**How a failed run counts.** A run that ended with `run_failed` is counted in `failed_runs` and stays in `runs` and in every other column, with the verdict the checker gave it: it is never dropped. Dropping it would shrink n and hide exactly the runs in which the runtime did worst; a failed run that charged twice is a duplicate run, and one that sent no email is a missing-effect run. A run directory without a `verdict.json` fails the command, naming the directory, and so does a directory with no run directory: an aggregate never covers fewer runs than were made without saying so.

**No run is counted twice.** Each run directory's `config.json` must name the run the directory is named after, the rule of Section 1, so a copied run directory stops the aggregation; and a run id seen twice (a link to a run directory) stops it too, with exit status 2. A `verdict.json` that is not a verdict, and a damaged `config.json` or `events.jsonl`, stop it the same way, naming the file.

**The run count is reported, not required.** `runs` is the run count it finds in each cell: the aggregation does not require 30, so a cell with fewer or more runs is aggregated with its own count and interval, without a remark. That the matrix made 30 runs in every cell is checked by reading `runs`, and `compare` shows a cell whose `runs` differ between the architectures, not a cell that is short on both.

### 4. The cross-architecture rule

Runs are deterministic, so the same matrix on arm64 and on x86_64 must give the same counts in every cell. `python -m eoa.checker compare <a.csv> <b.csv>` compares the count columns of two aggregates (`runs`, `failed_runs`, `duplicate_runs`, `missing_runs`, `belief_mismatch_runs`, `duplicates`) and prints one line per cell whose counts differ and one per cell only one aggregate holds; it prints nothing when they agree, and exits 1 when it printed a line, as `diff` does. No tolerance and no test of significance applies: every differing cell is listed and explained in the report, since a difference between deterministic runs is a finding about the runtime or the harness, not noise. The intervals follow from the counts, and the times (`recovery_ms`, `run_ms`) differ between hosts by nature, so neither is compared; latency is reported per architecture, never pooled (plan Section 4.5).

A file that is not an aggregate is not compared: `compare` stops with exit status 2 and a reason that names the file, and prints no line, for a file that is missing, empty or not UTF-8, a header that lacks a compared column or names one twice, a row with a value too few or too many (a truncated `cells.csv`), a cell listed twice, a count that is not a decimal integer as the aggregate writes one, and a file with a header and no cell. Two damaged files never "agree", and a damaged file never "differs".

**Status 70, and three more kinds of input refused** (amended 2026-12-23, ticket 4a.3, #97). `verdict`, `aggregate` and `compare` end with exit status 70 and the traceback on stderr for an error of the checker itself: any exception that is not the checker's refusal of its input (amended 2026-12-24, below), a `ValueError` of its own logic included. Before, such a defect ended with status 2 when it was a `ValueError`, as if a file were damaged, and with Python's own status 1 otherwise, as if `compare` had printed a difference; with 70, status 1 "means nothing else in any command" (Section 1) for a defect too. Status 2 is unchanged, for input that cannot be read or judged, and so is status 1, `compare`'s "a difference was printed". Three kinds of input join those Sections 1 and 4 refuse with status 2 and a reason that names the file: in `state.json`, an effect id under 1 (`0` or a negative integer), since a service numbers its rows from 1, which Section 1 already requires of `ledger.csv`; in an aggregate `compare` reads, a cell whose workload, durability, fix or fault is not a value of the contract (`eoa.services.contract`), since `aggregate` writes only the cell of a `RunConfig`; and input nested too deeply to read (amended 2026-12-24, below), a JSON value deeper than the decoder reads or, in `config.json` and `verdict.json`, within a few levels of that depth, where it parses and cannot then be checked. The verdict's fields, the aggregate's columns, the file formats and the statuses of valid input are unchanged.

**A failed write ends with status 2, and deep nesting was refused before** (amended 2026-12-24, ticket 4b.1, #117). Two statements of the amendment of 2026-12-23 above say more than the code does. This paragraph corrects them, and changes no behaviour of the checker. First, status 70 is not for "any exception that is not the checker's refusal of its input": `verdict`, `aggregate` and `compare` also end with exit status 2, with the reason on stderr, for the system's refusal (an `OSError`, whose text the checker prints as the reason: it names the path only when the system's error carries one, which a write that fails once the file is open, on a full disk, does not) to read an input file or to write the command's output. A failure to write the checker's output, `verdict.json` or the aggregate (a directory without permission, a full disk), therefore ends with status 2, as a missing input file does, and never with 70: it is no error of the checker itself. Status 70 is for every exception that is neither the checker's refusal of its input (`InputError`, `eoa.checker.files`) nor an `OSError`. Second, of the "three kinds of input" that amendment lists as joining those refused, input nested too deeply was new only in part. A JSON value deeper than the decoder reads was refused with status 2 before ticket 4a.3 (PR #114) too: `eoa.checker.files` has turned the decoder's `RecursionError` into the refusal of the file since the readers of ticket 3.1 (#11). What ticket 4a.3 added is the case within a few levels of that depth, in `config.json` and `verdict.json`, where the value parses and cannot then be checked. The other two kinds, an effect id under 1 in `state.json` and a cell off the contract in an aggregate, were new as stated.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| The normal-approximation (Wald) interval | It is [0, 0] at 0 of 30 and [1, 1] at 30 of 30, the two outcomes most cells show, and can leave [0, 1] near them. |
| The Clopper-Pearson (exact) interval | It is conservative, 0 of 30 gives an upper bound of about 0.116, and needs the beta quantile, a dependency or a numerical routine the checker would have to carry; the Wilson bounds are a closed form and are the interval the plan names. |
| A Bayesian credible interval | It needs a prior the study has no reason to choose, for no gain at these sample sizes. |
| The exact quantile (1.959964...) for z | The interval is conventionally quoted with 1.96, the value ticket 3.1 states. At n = 30 no bound moves by more than 0.000004 between the two, and one stated two-decimal constant keeps the reference values reproducible by hand. |
| The duplicate-effect rate (duplicates over expected effects) as the headline | Effects of one run are not independent, so the interval would not hold, and one run with two duplicates would weigh as two. It is still reported, as `duplicates_per_run`. |
| Net the surplus of one tool against the shortfall of another | Two charges and no email would then be a clean run. |
| `belief_mismatch` whenever `duplicates` or `missing` is not 0 | It would add nothing to those fields. Comparing the state's effect ids with the ledger's also catches a state that holds an id the ledger does not, and stays false while the agent has not claimed to be done. |
| A ledger row of an unexpected tool is also a belief mismatch (compare every tool the ledger holds) | The state has no key for such a tool, so the comparison would be between nothing and a row, a second name for the duplicate it already is; the maintainer decided on 2026-12-22 that it stays a duplicate only. |
| Report unreadable input with exit status 1, or let the error's traceback end the command | Status 1 is `compare`'s difference, which a workflow reads as a finding between the architectures; a damaged artifact would be reported as one. |
| Drop failed runs from the cell, or aggregate without them | n would vary by cell for a reason correlated with the outcome, and the worst runs would vanish from the rates. |
| Compare the architectures with a tolerance or a significance test | A test of two proportions treats a difference as chance; between deterministic runs there is no chance to account for, and a tolerance would hide the one differing run that needs an explanation. |

## Consequences

**Positive**:
- Every rate of the matrix carries an interval that is meaningful at 0 of 30 and 30 of 30, and the report can state what 30 clean runs do and do not show.
- The verdict's three outcome fields have one mechanical definition each, pinned by tests on planted run directories, so the same run directory always gives the same verdict on every architecture.
- A failed run, an unjudged run and an architecture difference are each visible in the aggregate or stop it; none can be lost silently.

**Negative / Trade-offs**:
- With 30 runs, a rate of 0 is bounded only below about 11%; a tighter bound needs more runs per cell and a longer matrix.
- The Wilson interval assumes independent runs with one underlying rate. Deterministic runs satisfy it trivially when they all agree; a cell that splits (say 12 of 30) is reported with its interval, but is first of all a non-determinism to explain.
- `belief_mismatch` reads the state keys of W1 (`charge_id`, `email_id`, `done`); a new workload must declare its expected effects and its state keys to the checker before it can be judged.
- `compare` is exact, so a single differing run fails it; that is the intent, and the report explains each such cell.

## Validation

- `tests/unit/checker/` (native tier, `make gate-unit` and the `native` CI job on all three runner classes): the verdict on planted run directories (a clean run, a duplicate charge, a missing email, each belief-mismatch case, crashes and a failed run), the Wilson bounds against reference values computed independently of the code, the aggregate of several cells, the comparison, and the checker loading without libpq.
- `tests/unit/checker/test_adr_0008.py` reads z, the aggregate's columns and W1's state keys from the code and finds them here, so this ADR and the code cannot drift apart unseen.
- The baseline matrix of Sprint 3 (ticket 3.2, #12) judges every run with these rules and uploads its `cells.csv`, which is read against H1 (plan Section 3.2) cell by cell.

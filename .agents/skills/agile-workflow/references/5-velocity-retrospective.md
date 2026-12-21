## 5. Velocity & Retrospective

After each sprint:
- Count completed vs. planned agent phases (not story points).
- Note any tickets that required > 3 phases (candidate for process improvement).
- Update `docs/CONTEXT.md` if new domain terms emerged during the sprint.
- Note any recurring agent failure modes for skill refinement.
- For each hotfix released since the last review (template ADR 0043), add a note on the next sprint review: why the defect escaped, and a follow-up ticket when the root cause needs one.

**The retrospective record** (#956): the sprint review lives in the sprint PR body, so it reaches the maintainer who merges the sprint and no review finding is lost between sprints. The body carries two sections after `## Verification & Empirical Evidence`:
- `## Retrospective`: a few numbered lines on what went well, what did not, and what changes, from the notes above.
- `## Follow-ups`: one list item per follow-up the sprint left open, each a Reviewer finding or nit not fixed in its PR, an open point of a report, or a gap found while integrating. Each item is filed as an issue or dropped: `- #<n> <issue title>` for one filed (or already open), `- <follow-up>: dropped: <reason>` for one not worth an issue, with a reason a reader can check (fixed by another PR, a duplicate of another item, no longer applies). A follow-up the Lead proposes and the maintainer has not yet decided takes the proposed form until the Lead files or drops it: `agent-delivery` Section 2, The sprint retrospective. A sprint with no follow-up writes the single line `None`.

`scripts/sprint_integrate.py --preflight` (on the draft) and `--verify` (on the open sprint PR) fail when either section is missing or `## Retrospective` is empty, and fail naming each `## Follow-ups` item without a disposition. An item passes only when it starts with `#<n>`, holds an issue URL of this repository, includes `dropped: <reason>`, or includes `proposed: <reason>`; both commands list each proposed item as awaiting the maintainer. None of these forms counts inside a code span, nor does a `#<n>` that only names a pull request, and a reason on the next line, indented or not, still belongs to the item. The check's full rule lives in `agent-delivery` Section 2, The sprint retrospective. Who collects the follow-ups and writes both sections: the Integrator (`agent-delivery` Section 2, The sprint retrospective).

**Flow metrics** (#957): the evidence for `## Retrospective` is `python3 scripts/flow_metrics.py --sprint <sprint-issue>`, which reads GitHub state only and prints per ticket the cycle time (from the branch's earliest activity entry of any type, or the PR's creation when that is earlier, to merge), the review wait (PR ready to first verdict), the merge wait (from the last `APPROVE` at or before the merge to the merge), the `CHANGES` rounds and the rebases, then the sprint's median and p85 over the merged tickets. Cite those numbers in the retrospective lines on where tickets waited and which needed rework. Before planning the next milestone, `--milestone <title>` gives the same figures across its sprints; `--format csv` prints them for a spreadsheet.

---

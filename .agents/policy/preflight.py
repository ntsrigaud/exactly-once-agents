#!/usr/bin/env python3
"""The delivery preflight line a prompt-submit hook adds to a delivery request (#716).

Runtime-neutral: `context_line(prompt, config)` takes the prompt text and the parsed
`.agents/config.json` and returns PREFLIGHT_LINE, or None. It returns the line only when
`delivery_mode` is `delegated` or `prototype`, `preflight_hook` is true (the default when the
key is missing), and the prompt names one of DELIVERY_TERMS as whole words, ignoring case.
Anything malformed (a config that is not an object, a prompt that is not text, a
`preflight_hook` that is not a boolean) returns None. The module never stores, logs, or prints
the prompt; the runtime adapters write only the returned line.

Wired by runtime (each adapter file states it):
- Claude Code: adapter_claude_prompt.py, the UserPromptSubmit hook in .claude/settings.json.
- Antigravity, Grok Build, Neo: not wired; their adapters say why.
"""
import json
import re

PREFLIGHT_LINE = ("Delivery preflight: load agent-delivery Section 1 and agile-workflow "
                  "Section 3 before acting.")

# The modes in which the Lead follows the delivery preflight (agent-delivery Section 1).
DELIVERY_MODES = ("delegated", "prototype")

# The one list of words and phrases that make a prompt a delivery request: triage, planning, a
# sprint, a milestone, implementation, or a template update. Each matches as whole words; a
# phrase matches across any run of whitespace.
DELIVERY_TERMS = (
    "triage", "triaged", "triaging",
    "plan", "plans", "planned", "planning",
    "sprint", "sprints",
    "milestone", "milestones",
    "implement", "implements", "implemented", "implementing", "implementation",
    "template update", "update the template", "update template",
)

_PATTERN = re.compile(
    r"\b(?:" + "|".join(r"\s+".join(map(re.escape, term.split())) for term in DELIVERY_TERMS)
    + r")\b",
    re.IGNORECASE)


def load_config(path):
    """The config at `path` as a dict; {} when it is missing, unreadable, or not an object."""
    try:
        with open(path, encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def context_line(prompt, config):
    """PREFLIGHT_LINE when `prompt` is a delivery request under `config`, else None."""
    if not isinstance(config, dict) or not isinstance(prompt, str):
        return None
    if config.get("delivery_mode") not in DELIVERY_MODES:
        return None
    if config.get("preflight_hook", True) is not True:
        return None
    return PREFLIGHT_LINE if _PATTERN.search(prompt) else None

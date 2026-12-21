# =============================================================================
# Makefile — quality gate interface (starter from the agent orchestration template)
#
# .agents/config.json points lint_command and test_command at these targets, so CI, the
# Claude Code stop gate, and humans run the same checks. Until the project has code, they check
# the agent configuration and policy. Add the language's lint and test commands to these
# targets, then add a `coverage` target that fails below coverage_threshold and set
# coverage_command to `make coverage` (template ADR 0005):
#
#   COVERAGE_THRESHOLD := $(shell python3 -c "import json; print(json.load(open('.agents/config.json'))['coverage_threshold'])")
#
# POLICY_TESTS, optional, is a unittest -p pattern that limits `make test` to the matching policy
# test modules (`make test POLICY_TESTS=test_policy.py`). Unset, `make test` runs the whole suite.
#
# AGENT_POLICY_TESTS_RAN=1 is set by the Quality Gate after Gate 1b ran the policy suite, so the
# gate's `make test` skips its second run of the same tests (#987). AGENT_POLICY_TESTS_SKIPPED=1
# is set when Gate 1b skipped the suite because no changed path can affect it, so `make test`
# skips it too (#1462). Never set either by hand.
# =============================================================================

.PHONY: help lint test

help:
	@echo "Available targets:"
	@echo "  lint   Validate agent configuration, policy sources, and the Claude skill mirror"
	@echo "  test   Run the agent policy test suite (POLICY_TESTS=<pattern> runs only those modules)"

lint:
	python3 -m json.tool .agents/config.json > /dev/null
	python3 -m py_compile .agents/policy/*.py .agents/policy/tests/*.py
	./scripts/sync-claude-skills.sh --check

test:
ifeq ($(AGENT_POLICY_TESTS_RAN),1)
	@echo "Policy tests skipped: AGENT_POLICY_TESTS_RAN=1, Gate 1b of the Quality Gate ran them."
else ifeq ($(AGENT_POLICY_TESTS_SKIPPED),1)
	@echo "Policy tests skipped: AGENT_POLICY_TESTS_SKIPPED=1, Gate 1b judged them unaffected."
else
	python3 -m unittest discover -s .agents/policy/tests$(if $(POLICY_TESTS), -p '$(POLICY_TESTS)')
endif

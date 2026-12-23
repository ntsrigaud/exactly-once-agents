# =============================================================================
# Makefile — quality gate interface (starter from the agent orchestration template)
#
# .agents/config.json points lint_command, test_command and coverage_command at these targets, so
# CI, the Claude Code stop gate, and humans run the same checks. `lint` and `test` check the
# agent configuration and policy; `gate-lint`, `gate-test` and `coverage` add the project's own
# lint, type check, tests and coverage, which fail below coverage_threshold (template ADR 0005;
# ADR 0010 says where each runs).
#
# POLICY_TESTS, optional, is a unittest -p pattern that limits `make test` to the matching policy
# test modules (`make test POLICY_TESTS=test_policy.py`). Unset, `make test` runs the whole suite.
#
# AGENT_POLICY_TESTS_RAN=1 is set by the Quality Gate after Gate 1b ran the policy suite, so the
# gate's `make test` skips its second run of the same tests (#987). AGENT_POLICY_TESTS_SKIPPED=1
# is set when Gate 1b skipped the suite because no changed path can affect it, so `make test`
# skips it too (#1462). Never set either by hand.
# =============================================================================

.PHONY: help lint test docker-test lock image image-check unit check it-up it-down it \
	matrix cell \
	gate-lint gate-test coverage coverage-threshold gate-check gate-unit \
	native-check-elsewhere native-unit-elsewhere

# eoa-app and its Compose stack (ADR 0009). Every Compose command names an `eoa-` project and
# deploy/compose.yaml, the one form the command policy exempts (ADR 0003). The image is tagged
# with the commit; IT_ID names the stack, so stacks of several sessions run side by side.
# EOA_GIT_SHA, the whole commit, goes to the stack's runner, where the harness records it in
# each run's versions.json (ticket 3.2). IT_PROJECT is the stack of the target that runs:
# `matrix` and `cell` set their own below.
# EOA_IMAGE_ID, the id of the image the stack starts from, goes to the runner the same way: the
# harness records it as image_id and starts no run without it. IT_UP reads it from the image
# that carries the tag when the stack starts, after `image` built it, so it names the image of
# this tree also when the tree has uncommitted changes, which the commit alone would misname.
# A failing inspect fails the start: the stack never runs without the id.
EOA_TAG ?= $(shell git rev-parse --short=12 HEAD)
EOA_GIT_SHA ?= $(shell git rev-parse HEAD)
IT_ID ?= local
IT_PROJECT = eoa-it-$(IT_ID)
COMPOSE = EOA_GIT_SHA=$(EOA_GIT_SHA) EOA_TAG=$(EOA_TAG) docker compose -p $(IT_PROJECT) -f deploy/compose.yaml
LOCK_CONTAINER := eoa-lock-$(IT_ID)
LEFTOVER_FILTER = -q --filter label=com.docker.compose.project=$(IT_PROJECT)
IMAGE_ID = docker image inspect --format '{{.Id}}' eoa-app:$(EOA_TAG)
IT_UP = image_id="$$($(IMAGE_ID))" && \
	EOA_IMAGE_ID="$$image_id" $(COMPOSE) up --detach --wait --wait-timeout 180
# it-down: remove the stack with its volumes, then fail while anything of the project remains.
# Each listing is its own assignment, so a failing docker command fails the check. A leftover
# ends the recipe with LEFTOVER_STATUS: 3 for `matrix` and `cell`, where 1 is the harness's own.
LEFTOVER_STATUS = 1
IT_DOWN = $(COMPOSE) down --volumes --remove-orphans && \
	containers="$$(docker ps -a $(LEFTOVER_FILTER))" && \
	networks="$$(docker network ls $(LEFTOVER_FILTER))" && \
	volumes="$$(docker volume ls $(LEFTOVER_FILTER))" && \
	if [ -n "$$containers$$networks$$volumes" ]; then \
	echo "it-down: $(IT_PROJECT) still has: $$containers $$networks $$volumes" >&2; exit $(LEFTOVER_STATUS); fi && \
	echo "it-down: no container, network or volume of $(IT_PROJECT) remains"

help:
	@echo "Available targets:"
	@echo "  gate-lint    lint, then the check role in the gate-check stage, no image (in GitHub Actions: names eoa CI's native job)"
	@echo "  gate-test    test, then the unit role in the gate-unit stage, no image (in GitHub Actions: names eoa CI's native job)"
	@echo "  coverage     Check fail_under against coverage_threshold, then the unit role, which enforces it"
	@echo "  lint         Validate agent configuration, policy sources, and the Claude skill mirror"
	@echo "  test         Run the agent policy test suite (POLICY_TESTS=<pattern> runs only those modules)"
	@echo "  docker-test  Static checks of the image, lock, Compose stack, Makefile and CI workflow"
	@echo "  lock         Resolve uv.lock from pyproject.toml in the image's lock stage (no host uv)"
	@echo "  image        Build eoa-app:<commit> (EOA_TAG) from docker/Dockerfile"
	@echo "  image-check  Build the image, print versions.json and run the all-in-one hello-world in it"
	@echo "  unit         Build the image, then pytest tests/unit and tests/property inside it"
	@echo "  check        Build the image, then ruff on src and tests and mypy on src/eoa inside it"
	@echo "  it-up        Build the image, start the stack eoa-it-<IT_ID> and wait until it is healthy"
	@echo "  it           it-up, the integration run in the runner (PYTEST_ARGS=<args> to pytest), then it-down"
	@echo "  it-down      Remove the stack with its volumes, then fail on any leftover"
	@echo "  matrix       Run shard SHARD=i/n (default 1/1) of the matrix MATRIX=<name> (default baseline) of experiments/matrix.yaml on a stack of its own; its runs and aggregate land in experiments/runs/<prefix>/ (RUN_PREFIX, default the UTC time)"
	@echo "  cell         Run one cell of the baseline matrix, CELL=<durability>/<fix>/<fault>, the same way, and print its aggregate row"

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

docker-test:
	python3 -m unittest discover -s docker/tests -p 'test_*.py'

# uv.lock is resolved in the image's lock stage and copied out, so no host needs uv.
lock:
	docker build -f docker/Dockerfile --target lock -t eoa-app:lock .
	docker create --name $(LOCK_CONTAINER) eoa-app:lock
	status=0; docker cp $(LOCK_CONTAINER):/app/uv.lock uv.lock || status=$$?; \
	docker rm $(LOCK_CONTAINER); exit $$status

image:
	docker build -f docker/Dockerfile -t eoa-app:$(EOA_TAG) .

image-check: image
	docker run --rm --read-only --tmpfs /tmp --cap-drop ALL eoa-app:$(EOA_TAG) versions
	docker run --rm --read-only --tmpfs /tmp --cap-drop ALL eoa-app:$(EOA_TAG) allinone hello

# The native tier (ticket 2.4) inside eoa-app, built from this tree, so no host needs uv, ruff,
# mypy or pytest: the entrypoint's `unit` and `check` roles, the commands the native CI jobs run
# on the runner. `docker run --rm` (a form the template allows, ADR 0003) leaves no container,
# and the run has no network and no host mount.
NATIVE_RUN := docker run --rm --read-only --tmpfs /tmp --cap-drop ALL --network none

unit: image
	$(NATIVE_RUN) eoa-app:$(EOA_TAG) unit

check: image
	$(NATIVE_RUN) eoa-app:$(EOA_TAG) check

it-up: image
	$(IT_UP)

it-down:
	$(IT_DOWN)

# The steps of it-up and the integration run, then the steps of it-down whatever their outcome,
# with the first failing status. A failed start is taken down too, so it never depends on it-up.
# No recursive $(MAKE): `make -n it` must print the recipe, never run it.
it: image
	status=0; { $(IT_UP) && \
	$(COMPOSE) exec -T runner /app/docker/entrypoint.sh it$(if $(PYTEST_ARGS), $(PYTEST_ARGS)); } || status=$$?; \
	$(IT_DOWN) || exit 1; exit $$status

# The harness on the Compose stack (ticket 3.2; `python -m eoa.harness`, the entrypoint's
# `matrix` role): `make matrix MATRIX=<name> SHARD=i/n` runs shard i of n of a matrix of
# experiments/matrix.yaml, and `make cell CELL=<durability>/<fix>/<fault>` one cell of MATRIX,
# 30 runs in baseline. Both print each run's verdict, then the aggregate of what they ran.
# Each runs in a stack of its own, eoa-mx-<IT_ID>-<i>of<n>, so the shards of a matrix run side
# by side and a run id is never met twice by a stack; the stack is removed whatever the outcome,
# as in `it`. The harness reads the matrix file of the image, /app/experiments/matrix.yaml, which
# `image` builds from this tree: it is given no file, so each run's versions.json names the
# image's matrix (matrix_file, matrix_sha256) and the checkout cannot differ from it. The run
# directories and the shard's aggregate, <prefix>-cells-<i>of<n>.csv, are in the runner's tmpfs,
# which `docker cp` cannot read: tar writes them to a file of the host, unpacked under
# RUNS_OUT/<prefix>/ (ADR 0005, Section 5).
# One directory per execution. RUN_PREFIX names one execution: the shards of one matrix share
# it, and it is never used again; unset, the recipe takes the UTC time. Each execution's run
# directories and aggregates are in RUNS_OUT/<prefix>/, so the runs of two executions are never
# aggregated as one: the matrix's cells.csv is `python -m eoa.checker aggregate` over that one
# directory, which holds the run directories of all its shards, since a shard holds only part
# of a cell's runs. A shard whose aggregate is there already is refused before the stack starts.
# A run directory without its verdict.json, which a shard that stopped midway leaves, is no
# result: it is moved to RUNS_OUT/<prefix>.incomplete/, kept for the diagnosis and out of every
# aggregate.
# Status of the recipe (make itself then ends with 2, and names this one): the harness's (1: a
# run off its cell's expectation or ended run_failed, and nothing else; 2: the shard could not
# be run; 70: an error of the harness itself), 2 for a prefix used already, or 3 when the stack
# did not start, the runs could not be copied or something of the stack remains.
MATRIX ?= baseline
SHARD ?= 1/1
RUNS_OUT ?= experiments/runs
HARNESS_RUNS := /tmp/eoa-harness/experiments/runs
SHARD_LABEL = $(subst /,of,$(SHARD))
matrix cell: IT_PROJECT = eoa-mx-$(IT_ID)-$(SHARD_LABEL)
matrix cell: LEFTOVER_STATUS = 3

ifneq ($(filter cell,$(MAKECMDGOALS)),)
ifeq ($(strip $(CELL)),)
$(error cell: set CELL=<durability>/<fix>/<fault>, as in `make cell CELL=sync/none/T4`)
endif
endif

MATRIX_RUN = $(COMPOSE) exec -T runner /app/docker/entrypoint.sh matrix $(MATRIX) \
	--shard $(SHARD) --prefix "$$prefix"$(if $(CELL), --cell $(CELL))
# Unpack the runner's runs into the execution's directory, then move every run directory
# without a verdict.json out of it; one that is there already from an earlier copy fails.
MATRIX_COPY = $(COMPOSE) exec -T runner tar -C $(HARNESS_RUNS) -cf - . > "$$archive" && \
	mkdir -p "$$out" && tar -C "$$out" -xf "$$archive" && \
	kept=0 && \
	for run in "$$out"/*/; do \
	if [ -d "$$run" ] && [ ! -f "$$run/verdict.json" ]; then \
	name="$$(basename "$$run")"; \
	echo "matrix: $$name has no verdict.json: moved to $$out.incomplete, it is no result" >&2; \
	{ mkdir -p "$$out.incomplete" && [ ! -e "$$out.incomplete/$$name" ] && \
	mv "$$out/$$name" "$$out.incomplete/$$name"; } || kept=1; \
	fi; \
	done && \
	[ $$kept -eq 0 ]
# No recursive $(MAKE), as in `it`. The archive is a temporary file, removed in every case.
MATRIX_RECIPE = status=0; prefix="$(RUN_PREFIX)"; \
	[ -n "$$prefix" ] || prefix="$$(date -u +%Y%m%dT%H%M%SZ)"; \
	out="$(RUNS_OUT)/$$prefix"; \
	if [ -e "$$out/$$prefix-cells-$(SHARD_LABEL).csv" ]; then \
	echo "matrix: $$out holds the aggregate of shard $(SHARD) already; a prefix names one execution: take another RUN_PREFIX" >&2; \
	exit 2; fi; \
	archive="$$(mktemp "$${TMPDIR:-/tmp}/eoa-runs.XXXXXX")" || exit 3; \
	{ $(IT_UP); } || status=3; \
	if [ $$status -eq 0 ]; then \
	$(MATRIX_RUN) || status=$$?; \
	{ $(MATRIX_COPY); } || { \
	echo "matrix: the runs of this shard were not copied whole to $$out" >&2; \
	[ $$status -ne 0 ] || status=3; }; \
	fi; \
	rm -f "$$archive"; \
	$(IT_DOWN) || exit 3; exit $$status

matrix: image
	$(MATRIX_RECIPE)

cell: image
	$(MATRIX_RECIPE)

# The configured gates (ADR 0010; .agents/config.json names them, ticket 2b.2): the template's
# checks, then the project's own. On a host, the project's run as RUN steps of a gate stage of
# docker/Dockerfile (gate-check, gate-unit), on the image's environment built from the tree, so
# no host needs uv. The build has a cache-only output, so a gate run creates no image, tagged or
# untagged, which agents may be denied the right to remove (ADR 0003); the stage is never taken
# from the cache, so each run prints the role's results, and a failing role fails the build.
# In GitHub Actions (GITHUB_ACTIONS=true) the template's
# Quality Gate runs these on a runner without Docker or the locked environment: there the
# project's part prints the eoa CI job that runs it, as a notice, and only that part passes
# without running. The native job of .github/workflows/eoa-ci.yml runs the same roles on the
# three runner classes.
ifeq ($(GITHUB_ACTIONS),true)
GATE_CHECK := native-check-elsewhere
GATE_UNIT := native-unit-elsewhere
else
GATE_CHECK := gate-check
GATE_UNIT := gate-unit
endif

GATE_BUILD = docker buildx build -f docker/Dockerfile --progress=plain --output type=cacheonly \
	--no-cache-filter gate-$(1) --target gate-$(1) .

gate-check:
	$(call GATE_BUILD,check)

gate-unit:
	$(call GATE_BUILD,unit)

gate-lint: lint $(GATE_CHECK)

gate-test: test $(GATE_UNIT)

# The unit role enforces the threshold (pyproject.toml's fail_under); coverage-threshold first
# fails when fail_under is not coverage_threshold of .agents/config.json, the one it must equal.
coverage: coverage-threshold $(GATE_UNIT)

COVERAGE_PIN := import json, sys, tomllib; \
	threshold = json.load(open('.agents/config.json'))['coverage_threshold']; \
	fail_under = tomllib.load(open('pyproject.toml', 'rb'))['tool']['coverage']['report']['fail_under']; \
	verdict = 'is' if fail_under == threshold else 'is not'; \
	print(f'coverage: pyproject.toml fail_under {fail_under} {verdict} coverage_threshold {threshold} (.agents/config.json)'); \
	sys.exit(fail_under != threshold)

coverage-threshold:
	python3 -c "$(COVERAGE_PIN)"

native-check-elsewhere:
	@echo "::notice title=Project lint (ADR 0010)::not run here: GITHUB_ACTIONS is set and this job has no Docker; eoa CI job native runs it on the three runner classes: bash docker/entrypoint.sh check"

native-unit-elsewhere:
	@echo "::notice title=Project tests and coverage (ADR 0010)::not run here: GITHUB_ACTIONS is set and this job has no Docker; eoa CI job native runs them on the three runner classes: bash docker/entrypoint.sh unit"

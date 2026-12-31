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

.PHONY: help build up restart status logs down app-up app-down \
	lint test docker-test lock image image-check unit check it-up it-down it \
	matrix cell bench \
	gate-lint gate-test coverage coverage-threshold gate-check gate-unit \
	native-check-elsewhere native-unit-elsewhere \
	llm-pins llm-image llm-eval-orders llm-retention

# Targets, and the prerequisites of one, run in the order they are written, also under `make -j`:
# `make down up` would otherwise start what it is still removing (#246).
.NOTPARALLEL:

# `make help` shows the targets a person types, at most 16, one short line each. The comment above
# every other target starts with "Internal:" and says who calls it (docker/tests/test_targets.py).

# eoa-app and its Compose stack (ADR 0009). Every Compose command names an `eoa-` project and
# deploy/compose.yaml, the one form the command policy exempts (ADR 0003), but for the targets
# of the application at the end: the maintainer decides who runs those. The image is tagged
# with the commit; IT_ID names the stack, so stacks of several sessions run side by side.
# EOA_GIT_SHA, the whole commit, goes to the stack's runner, where the harness records it in
# each run's versions.json (ticket 3.2). IT_PROJECT is the stack of the target that runs:
# `matrix` and `cell` set their own below.
# EOA_IMAGE_ID, the id of the image the stack starts from, goes to the runner the same way: the
# harness records it as image_id and starts no run without it. IT_UP reads it from the image
# that carries the tag when the stack starts, after `image` built it, so it names the image of
# this tree also when the tree has uncommitted changes, which the commit alone would misname.
# A failing inspect fails the start: the stack never runs without the id.
#
# The commit is read from the checkout, never taken from the caller: EOA_GIT_SHA is the commit
# of HEAD and EOA_TAG its first 12 digits, whatever the environment holds (`override`, so not
# even `make -e` changes it). A value given to make that names another commit is refused, with
# make's status 2 and before anything runs, for every target the commit names (COMMIT_TARGETS):
# EOA_GIT_SHA from the environment or the command line, and EOA_TAG from the environment, where
# a variable a shell still exports would otherwise misname every result. The other targets are
# never refused, so `it-down` and the gates run whatever the shell exports. EOA_TAG on the
# command line stays (`make it EOA_TAG=mine`): typed with the command, it names the local image
# and claims nothing, since each result carries the image's id, compared with the stack below.
# Without a checkout (a source archive, a job without git) only the caller knows the commit:
# EOA_GIT_SHA is then required, as 40 hexadecimal digits, and is the tag unless EOA_TAG is set.
# The values are read with $(value), so make never expands what the environment holds.
# A checkout is this directory only where it is the top of one: in a source tree unpacked
# inside another checkout, git answers with the commit of the repository above, which is not
# the tree's (#98). Such a tree is one without a checkout: the caller names the commit, and
# the refusal names the checkout above (GIT_ABOVE), whose commit is never taken.
# git is asked without the caller's GIT_DIR and GIT_WORK_TREE (GIT): with either exported, git
# answers in any directory as at the top of the checkout the variable names, and a tree that is
# no checkout would take that repository's commit (#98). So the tree is judged by what it
# holds, a refusal names the variables that were there and not read (GIT_NOT_READ), and a
# checkout reads its own commit whatever they name.
COMMIT_TARGETS := image image-check unit check it-up it matrix cell bench llm-image build up restart app-up
GIT := env -u GIT_DIR -u GIT_WORK_TREE git
GIT_NAMED := $(strip $(foreach name,GIT_DIR GIT_WORK_TREE,$(if $(findstring environment,$(origin $(name))),$(name))))
GIT_NOT_READ :=
ifneq ($(GIT_NAMED),)
GIT_NOT_READ := ; git is asked without these of the environment, which name no checkout of this tree: $(GIT_NAMED)
endif
GIT_HEAD := $(shell $(GIT) rev-parse HEAD 2>/dev/null)
GIT_ABOVE :=
ifneq ($(GIT_HEAD),)
ifneq ($(shell $(GIT) rev-parse --show-cdup 2>/dev/null),)
GIT_ABOVE := $(shell $(GIT) rev-parse --show-toplevel 2>/dev/null)
GIT_HEAD :=
endif
endif
COMMIT_GIVEN := $(value EOA_GIT_SHA)
TAG_GIVEN := $(value EOA_TAG)
COMMIT_REFUSED :=
ifneq ($(GIT_HEAD),)
GIT_TAG := $(shell $(GIT) rev-parse --short=12 HEAD 2>/dev/null)
ifneq ($(origin EOA_GIT_SHA),undefined)
ifneq ($(COMMIT_GIVEN),$(GIT_HEAD))
COMMIT_REFUSED := EOA_GIT_SHA=$(COMMIT_GIVEN) from the $(origin EOA_GIT_SHA) is not the commit of this checkout, $(GIT_HEAD): unset it, the Makefile reads the commit from the checkout
endif
endif
ifneq ($(findstring environment,$(origin EOA_TAG)),)
ifneq ($(TAG_GIVEN),$(GIT_TAG))
COMMIT_REFUSED := EOA_TAG=$(TAG_GIVEN) from the environment is not the tag of this checkout's commit, $(GIT_TAG): unset it, or name another tag on the command line of make
endif
endif
override EOA_GIT_SHA := $(GIT_HEAD)
ifneq ($(origin EOA_TAG),command line)
override EOA_TAG := $(GIT_TAG)
endif
else
# Hexadecimal digits alone are safe to hand to a shell, which counts them.
COMMIT_NOT_HEX := $(subst 0,,$(subst 1,,$(subst 2,,$(subst 3,,$(subst 4,,$(subst 5,,$(subst 6,,$(subst 7,,$(subst 8,,$(subst 9,,$(subst a,,$(subst b,,$(subst c,,$(subst d,,$(subst e,,$(subst f,,$(COMMIT_GIVEN)))))))))))))))))
COMMIT_LENGTH :=
ifeq ($(words $(COMMIT_GIVEN))$(COMMIT_NOT_HEX),1)
COMMIT_LENGTH := $(strip $(shell printf '%s' $(COMMIT_GIVEN) | wc -c))
endif
ifeq ($(COMMIT_LENGTH),40)
override EOA_GIT_SHA := $(COMMIT_GIVEN)
else
override EOA_GIT_SHA :=
ifeq ($(GIT_ABOVE),)
COMMIT_REFUSED := there is no git checkout here to read the commit from: EOA_GIT_SHA must name it, as 40 hexadecimal digits$(GIT_NOT_READ)
else
COMMIT_REFUSED := this directory is not itself a git checkout: it lies inside the checkout $(GIT_ABOVE), whose commit is not this tree's and is not taken: EOA_GIT_SHA must name the commit, as 40 hexadecimal digits$(GIT_NOT_READ)
endif
endif
EOA_TAG ?= $(EOA_GIT_SHA)
endif
ifneq ($(COMMIT_REFUSED),)
ifneq ($(filter $(COMMIT_TARGETS),$(MAKECMDGOALS)),)
$(error $(COMMIT_REFUSED))
endif
endif
IT_ID ?= local
# A target takes its settings from the command line alone (#246). One that a shell still exports is
# refused, with make's status 2 and before anything runs: with it, `make down` would remove another
# shop than the one that is meant, and `make matrix` run a part of the matrix. The table names, for
# each setting, the targets that read it, the shop's all together; docker/tests/test_targets.py
# holds it to the recipes. What else comes from the environment has its own rule: the commit above,
# the template's switches (POLICY_TESTS and the two at the top) and GITHUB_ACTIONS.
SHOP := build up restart status logs down app-up app-down
BUILDERS := image image-check unit check it-up it matrix cell bench llm-image
USES_IT_ID := $(SHOP) it-up it it-down matrix cell bench lock
USES_EOA_APP_PORT := $(SHOP)
USES_APP_SECRETS := $(SHOP)
USES_SERVICE := logs
USES_PULL_TRIES := $(SHOP) $(BUILDERS)
USES_PULL_WAIT := $(SHOP) $(BUILDERS)
USES_PYTEST_ARGS := it
USES_MATRIX := matrix cell
USES_SHARD := matrix cell
USES_CELL := matrix cell
USES_RUNS_OUT := matrix cell
USES_COPY_TURN_WAIT := matrix cell
USES_RUN_PREFIX := matrix cell bench
USES_BENCH_OUT := bench
USES_EOA_LLM_URL := llm-eval-orders llm-retention
USES_EOA_LLM_MODEL := llm-eval-orders llm-retention
USES_EOA_LLM_ARCH := llm-eval-orders llm-retention
SETTINGS := $(patsubst USES_%,%,$(filter USES_%,$(.VARIABLES)))
EXPORTED := $(strip $(foreach name,$(SETTINGS),$(if $(filter $(USES_$(name)),$(MAKECMDGOALS)),$(if $(findstring environment,$(origin $(name))),$(name)))))
ifneq ($(EXPORTED),)
$(error $(EXPORTED) comes from the environment: unset it, and give the value on the command line, as in `make $(firstword $(MAKECMDGOALS)) $(firstword $(EXPORTED))=<value>`)
endif
IT_PROJECT = eoa-it-$(IT_ID)
COMPOSE = EOA_GIT_SHA=$(EOA_GIT_SHA) EOA_TAG=$(EOA_TAG) docker compose -p $(IT_PROJECT) -f deploy/compose.yaml
LOCK_CONTAINER := eoa-lock-$(IT_ID)
LEFTOVER_FILTER = -q --filter label=com.docker.compose.project=$(IT_PROJECT)
IMAGE_ID = docker image inspect --format '{{.Id}}' eoa-app:$(EOA_TAG)
IT_UP = image_id="$$($(IMAGE_ID))" && \
	EOA_IMAGE_ID="$$image_id" $(COMPOSE) up --detach --wait --wait-timeout 180
# The id is read from the tag, and Compose resolves the tag again when it creates each
# container: a second build of the same commit in between would give the runner the id of an
# image its stack does not run. So, once the stack is up, the image of every container of the
# project (all run eoa-app, deploy/compose.yaml) is compared with the id the runner was given,
# and nothing runs on a stack that differs or whose images cannot be read: `it` and `it-up`
# fail, `matrix` and `cell` end with status 2. A recorded image_id is therefore the id of the
# image that made the run.
IT_SAME_IMAGE = containers="$$($(COMPOSE) ps --all --quiet)" && \
	{ [ -n "$$containers" ] || { \
	echo "image: $(IT_PROJECT) has no container whose image could be compared" >&2; false; }; } && \
	running="$$(docker inspect --format '{{.Image}}' $$containers)" && \
	{ count=0; others=""; \
	for id in $$running; do count=$$((count + 1)); \
	[ "$$id" = "$$image_id" ] || others="$$others $$id"; done; \
	if [ -n "$$others" ]; then \
	echo "image: $(IT_PROJECT) does not run the image whose id its runner was given, $$image_id: a container runs$$others" >&2; false; \
	else echo "image: the $$count containers of $(IT_PROJECT) run $$image_id, the id given to the runner"; fi; }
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
	@echo "The shop"
	@echo "  build            Build only the images whose files changed"
	@echo "  up               Build what changed, then start the shop on 127.0.0.1:8000"
	@echo "  restart          Build the app if it changed, then replace it; accounts stay"
	@echo "  status           List the containers; say whether the images are current"
	@echo "  logs             Print the latest logs (SERVICE=<name> for one service)"
	@echo "  down             Remove the shop and its data: accounts, payments, password"
	@echo ""
	@echo "Checks"
	@echo "  gate-lint        Check the format, the lint and the types"
	@echo "  gate-unit        Run the unit and property tests, with the coverage"
	@echo "  docker-test      Test the images, the stacks, this Makefile and the CI"
	@echo "  it               Run the integration tests on a stack of their own"
	@echo ""
	@echo "The experiment"
	@echo "  matrix           Run a matrix, or a part of it (MATRIX=<name> SHARD=<i>/<n>)"
	@echo "  cell             Run one cell (CELL=<durability>/<fix>/<fault>)"
	@echo "  bench            Measure what the fix adds to each call"
	@echo "  llm-eval-orders  Test the café's barista on 75 texts (EOA_LLM_URL)"
	@echo ""
	@echo "Maintenance"
	@echo "  lock             Resolve uv.lock again from pyproject.toml"
	@echo "  it-down          Remove a test stack that a stopped run left (IT_PROJECT=)"

# The agent configuration, the policy's sources and the skills' mirror.
# Internal: called by gate-lint.
lint:
	python3 -m json.tool .agents/config.json > /dev/null
	python3 -m py_compile .agents/policy/*.py .agents/policy/tests/*.py
	./scripts/sync-claude-skills.sh --check

# Internal: called by gate-test and the Quality Gate.
test:
ifeq ($(AGENT_POLICY_TESTS_RAN),1)
	@echo "Policy tests skipped: AGENT_POLICY_TESTS_RAN=1, Gate 1b of the Quality Gate ran them."
else ifeq ($(AGENT_POLICY_TESTS_SKIPPED),1)
	@echo "Policy tests skipped: AGENT_POLICY_TESTS_SKIPPED=1, Gate 1b judged them unaffected."
else
	python3 -m unittest discover -s .agents/policy/tests$(if $(POLICY_TESTS), -p '$(POLICY_TESTS)')
endif

docker-test:
	python3 scripts/run_tests.py -s docker/tests --timeout 600

# uv.lock is resolved in the image's lock stage and copied out, so no host needs uv.
lock:
	@$(call NEED_BUILDX,lock: the image build needs,$(README_START),3)
	DOCKER_BUILDKIT=1 docker build -f docker/Dockerfile --target lock -t eoa-app:lock .
	docker create --name $(LOCK_CONTAINER) eoa-app:lock
	status=0; docker cp $(LOCK_CONTAINER):/app/uv.lock uv.lock || status=$$?; \
	docker rm $(LOCK_CONTAINER); exit $$status

# Both Dockerfiles are built with BuildKit: the legacy builder, which Docker uses when the buildx
# plugin is missing, stops at the first `RUN --network=none`, many minutes later. So each image
# target asks for the plugin first (NEED_BUILDX, below), as the gates do. That the plugin is there
# does not say that `docker build` uses it: DOCKER_BUILDKIT=1 does, and goes before a value the
# shell exports and before what Docker is configured with.
# Then docker/pull.sh pulls the base images that are not here yet, by the digests the Dockerfile
# names, before the build looks them up: a build ends at the first lookup that fails, and one that
# failed for a moment ended the first start on a new machine (#188). A pull that fails is tried
# again: PULL_TRIES tries at most, PULL_WAIT seconds apart. Images that are here need no network.
PULL_TRIES ?= 5
PULL_WAIT ?= 10
PULL_BASES = sh docker/pull.sh "$(PULL_TRIES)" "$(PULL_WAIT)"

# It builds at each run, unlike `build`: no image of the experiment is taken for the tree's.
# Internal: called by it, it-up, matrix, cell, bench, image-check, unit and check.
image:
	@$(call NEED_BUILDX,image: the image build needs,$(README_START),3)
	@$(PULL_BASES) docker/Dockerfile
	DOCKER_BUILDKIT=1 docker build -f docker/Dockerfile -t eoa-app:$(EOA_TAG) .

# Prints versions.json and runs the all-in-one hello-world in the image.
# Internal: typed to check the image alone (docs/testing.md, the Image tier).
image-check: image
	docker run --rm --read-only --tmpfs /tmp --cap-drop ALL eoa-app:$(EOA_TAG) versions
	docker run --rm --read-only --tmpfs /tmp --cap-drop ALL eoa-app:$(EOA_TAG) allinone hello

# The native tier (ticket 2.4) inside eoa-app, built from this tree, so no host needs uv, ruff,
# mypy or pytest: the entrypoint's `unit` and `check` roles, the commands the native CI jobs run
# on the runner. `docker run --rm` (a form the template allows, ADR 0003) leaves no container,
# and the run has no network and no host mount.
NATIVE_RUN := docker run --rm --read-only --tmpfs /tmp --cap-drop ALL --network none

# Internal: typed to run the unit tests in the image itself (docs/testing.md).
unit: image
	$(NATIVE_RUN) eoa-app:$(EOA_TAG) unit

# Internal: typed to run ruff and mypy in the image itself (docs/testing.md).
check: image
	$(NATIVE_RUN) eoa-app:$(EOA_TAG) check

# Internal: typed to keep the integration stack up while working on a test (docs/testing.md).
it-up: image
	$(IT_UP) && $(IT_SAME_IMAGE)

it-down:
	$(IT_DOWN)

# The steps of it-up and the integration run, then the steps of it-down whatever their outcome,
# with the first failing status. A failed start is taken down too, so it never depends on it-up.
# No recursive $(MAKE): `make -n it` must print the recipe, never run it.
it: image
	status=0; { $(IT_UP) && $(IT_SAME_IMAGE) && \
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
# which `docker cp` cannot read: tar writes them to a file of the host, and they end under
# RUNS_OUT/<prefix>/ (ADR 0005, Section 5).
# One directory per execution. RUN_PREFIX names one execution: the shards of one matrix share
# it, and a prefix is used once; unset, the recipe takes the UTC time. Each execution's run
# directories and aggregates are in RUNS_OUT/<prefix>/, so the runs of two executions are never
# aggregated as one: the matrix's cells.csv is `python -m eoa.checker aggregate` over that one
# directory, which holds the run directories of all its shards, since a shard holds only part
# of a cell's runs. A shard whose aggregate is there already is refused before the stack starts.
# A run directory without its verdict.json, or with an empty one (a harness killed between
# opening the file and writing it), which a shard that stopped midway leaves, is no result: it
# is moved to RUNS_OUT/<prefix>.incomplete/, kept for the diagnosis and out of every aggregate.
# A shard touches nothing but its own runs, and nothing under a prefix is ever overwritten. The
# archive is unpacked into a fresh directory of this shard, RUNS_OUT/<prefix>.unplaced-<i>of<n>.*,
# beside the execution's and on its file system, and only what is in there is classified. Each
# run directory and the aggregate then move whole, by one rename each, so the shards of an
# execution copy side by side and none ever sees a half-unpacked run of another. Before
# anything moves, every name is looked for under <prefix>/ and <prefix>.incomplete/: one that
# is there already (a prefix used again after a shard stopped midway, or by another matrix
# with a cell in common) ends the recipe with 3, moves nothing, and leaves both copies whole,
# the earlier where it was and this shard's in its .unplaced directory, each named on stderr.
# The look and the moves are one turn, held as the directory RUNS_OUT/<prefix>.lock for the
# milliseconds they take, so two copies under one prefix cannot both find a name free. A turn
# not free within COPY_TURN_WAIT seconds (another copy holds it, or a killed recipe left the
# directory) fails the copy the same way, and names the `rmdir` that removes it. A turn that
# a killed recipe left would so be met only after the whole shard ran: the recipe therefore
# also looks for it before a stack starts, waits the same seconds for a copy that holds it
# to give it back, and ends with 3 and the same `rmdir` when it is still there, before any
# stack or run (#98). It does not take the turn then: the copy does, when it has runs to move.
# Both waits count their looks against COPY_TURN_WAIT, and a value `[` cannot compare (empty, a
# word, a fraction) would make them wait for as long as the turn is there: a COPY_TURN_WAIT
# that is not digits only is therefore refused first of all, with status 2 and its value.
# A stopped recipe (#98). SIGHUP, SIGINT and SIGTERM run `stopped`: it releases the turn when
# this recipe holds it (`held`, set once the turn is taken and emptied before it is given
# back, so the turn of another copy is never removed), removes the archive, names the shard's
# own directory when it still holds runs, takes the stack down and ends with 128 plus the
# signal's number. What it could not remove it names, with the command that does. A recipe
# that no signal reaches (SIGKILL, a host that stops) leaves its stack and perhaps the turn:
# so, before a stack starts, the project's containers are listed, and a project that has some
# (a run of this shard that is still going, or one that was killed) is refused with the
# `make it-down` that removes them, and nothing is started on it or taken down. A project
# without a container may still hold a network or a volume (containers removed by hand, a
# teardown that stopped midway), and a stack started on them would run on the volume of the
# run before: so its networks and volumes are listed next, and one that has some is refused
# the same way, each named.
# Status of the recipe (make itself then ends with 2, and names this one): the harness's (1: a
# run off its cell's expectation or ended run_failed, and nothing else; 2: the shard could not
# be run; 70: an error of the harness itself), 2 for a COPY_TURN_WAIT that is not a whole number
# of seconds, a prefix whose aggregate of this shard is
# there already or a stack that does not run the image whose id its runner was given, 3 (the
# turn of the prefix is not free, the project has containers, networks or volumes already, the
# stack did not start, the runs could not be copied,
# something of the stack remains, or a name of this shard is under the prefix already, which
# ends with 3 whatever the harness's own status was), or 129, 130 or 143 after SIGHUP, SIGINT
# or SIGTERM.
MATRIX ?= baseline
SHARD ?= 1/1
RUNS_OUT ?= experiments/runs
COPY_TURN_WAIT ?= 30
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
# The runner's runs, unpacked into a fresh directory of this shard beside the execution's.
MATRIX_STAGE = $(COMPOSE) exec -T runner tar -C $(HARNESS_RUNS) -cf - . > "$$archive" && \
	mkdir -p "$(RUNS_OUT)" && \
	stage="$$(mktemp -d "$(RUNS_OUT)/$$prefix.unplaced-$(SHARD_LABEL).XXXXXX")" && \
	tar -C "$$stage" -xf "$$archive"
# Move what the shard unpacked under the prefix, in one turn: 0 when all of it is in place and
# the shard's directory is gone, 4 when a name was there already and nothing moved, 1 otherwise.
MATRIX_PLACE = place() { \
	turn="$$out.lock"; waited=0; \
	mkdir -p "$$out" || return 1; \
	until mkdir "$$turn"; do \
	waited=$$((waited + 1)); \
	if [ $$waited -ge $(COPY_TURN_WAIT) ]; then \
	echo "matrix: $$turn was not free within $(COPY_TURN_WAIT) s: another copy under this prefix holds it, or a stopped one left it. If no make matrix or make cell runs under this prefix, remove it with: rmdir $$turn" >&2; \
	return 1; fi; \
	sleep 1; \
	done; \
	held="$$turn"; \
	taken=0; \
	for item in "$$stage"/*; do \
	[ -e "$$item" ] || continue; \
	name="$$(basename "$$item")"; \
	for there in "$$out/$$name" "$$out.incomplete/$$name"; do \
	if [ -e "$$there" ]; then taken=1; \
	echo "matrix: $$there is there already: it is not overwritten" >&2; fi; \
	done; \
	done; \
	if [ $$taken -ne 0 ]; then \
	echo "matrix: a prefix is used once: nothing of shard $(SHARD) was moved under $$out, its copy is kept whole in $$stage; take another RUN_PREFIX" >&2; \
	held=""; rmdir "$$turn"; return 4; fi; \
	moved=0; \
	for item in "$$stage"/*; do \
	[ -e "$$item" ] || continue; \
	name="$$(basename "$$item")"; dest="$$out"; \
	if [ -d "$$item" ] && [ ! -s "$$item/verdict.json" ]; then \
	dest="$$out.incomplete"; \
	echo "matrix: $$name has no verdict.json, or an empty one: moved to $$dest, it is no result" >&2; \
	mkdir -p "$$dest" || moved=1; \
	fi; \
	mv "$$item" "$$dest/$$name" || moved=1; \
	done; \
	held=""; rmdir "$$turn" || moved=1; \
	[ $$moved -eq 0 ] && rmdir "$$stage"; \
	}; place
# What a signal runs, `stopped <status> <signal>`, and the three signals that run it. The stack
# is taken down in a subshell: a leftover ends that one, and the recipe goes on to its status.
MATRIX_STOPPED = stopped() { trap '' HUP INT TERM; \
	echo "matrix: stopped by SIG$$2: shard $(SHARD) releases what it holds and takes $(IT_PROJECT) down" >&2; \
	if [ -n "$$held" ]; then \
	rmdir "$$held" || echo "matrix: $$held was not released: remove it with: rmdir $$held" >&2; fi; \
	[ -z "$$archive" ] || rm -f "$$archive"; \
	if [ -n "$$stage" ] && [ -d "$$stage" ]; then \
	echo "matrix: what shard $(SHARD) had unpacked and not yet moved under $$out is kept in $$stage" >&2; fi; \
	( $(IT_DOWN) ) || echo "matrix: $(IT_PROJECT) was not taken down whole: take it down with: make it-down IT_PROJECT=$(IT_PROJECT)" >&2; \
	exit $$1; }; \
	trap 'stopped 129 HUP' HUP; trap 'stopped 130 INT' INT; trap 'stopped 143 TERM' TERM
# No recursive $(MAKE), as in `it`. The archive is a temporary file, removed in every case.
MATRIX_RECIPE = status=0; prefix="$(RUN_PREFIX)"; \
	case "$(COPY_TURN_WAIT)" in ""|*[!0-9]*) \
	echo "matrix: COPY_TURN_WAIT='$(COPY_TURN_WAIT)' is not a whole number of seconds (digits only): no stack is started" >&2; \
	exit 2 ;; esac; \
	[ -n "$$prefix" ] || prefix="$$(date -u +%Y%m%dT%H%M%SZ)"; \
	out="$(RUNS_OUT)/$$prefix"; \
	if [ -e "$$out/$$prefix-cells-$(SHARD_LABEL).csv" ]; then \
	echo "matrix: $$out holds the aggregate of shard $(SHARD) already; a prefix names one execution: take another RUN_PREFIX" >&2; \
	exit 2; fi; \
	turn="$$out.lock"; waited=0; \
	while [ -e "$$turn" ]; do \
	waited=$$((waited + 1)); \
	if [ $$waited -ge $(COPY_TURN_WAIT) ]; then \
	echo "matrix: $$turn is there before shard $(SHARD) starts, and was not given back within $(COPY_TURN_WAIT) s: a copy under this prefix holds it, or a stopped make matrix or make cell left it; no stack is started. If none runs under this prefix, remove it with: rmdir $$turn" >&2; \
	exit 3; fi; \
	sleep 1; \
	done; \
	there="$$(docker ps -a $(LEFTOVER_FILTER))" || { \
	echo "matrix: the containers of $(IT_PROJECT) could not be listed: no stack is started" >&2; exit 3; }; \
	if [ -n "$$there" ]; then \
	echo "matrix: $(IT_PROJECT) has containers already: a run of shard $(SHARD) is still going, or a stopped one left them; nothing is started on them. If none runs, take it down with: make it-down IT_PROJECT=$(IT_PROJECT)" >&2; \
	exit 3; fi; \
	networks="$$(docker network ls $(LEFTOVER_FILTER))" && volumes="$$(docker volume ls $(LEFTOVER_FILTER))" || { \
	echo "matrix: the networks and volumes of $(IT_PROJECT) could not be listed: no stack is started" >&2; exit 3; }; \
	left=""; \
	for each in $$networks; do left="$$left network $$each,"; done; \
	for each in $$volumes; do left="$$left volume $$each,"; done; \
	if [ -n "$$left" ]; then \
	echo "matrix: $(IT_PROJECT) has no container but still has:$$left which a stopped run of shard $(SHARD) left; nothing is started on them. If none runs, remove them with: make it-down IT_PROJECT=$(IT_PROJECT)" >&2; \
	exit 3; fi; \
	archive=""; stage=""; held=""; $(MATRIX_STOPPED); \
	archive="$$(mktemp "$${TMPDIR:-/tmp}/eoa-runs.XXXXXX")" || exit 3; \
	{ $(IT_UP); } || status=3; \
	if [ $$status -eq 0 ]; then { $(IT_SAME_IMAGE); } || status=2; fi; \
	if [ $$status -eq 0 ]; then \
	$(MATRIX_RUN) || status=$$?; \
	placed=0; \
	if { $(MATRIX_STAGE); }; then $(MATRIX_PLACE) || placed=$$?; else placed=1; fi; \
	case $$placed in \
	0) ;; \
	4) status=3 ;; \
	*) echo "matrix: the runs of this shard were not copied whole to $$out$${stage:+; what is not there is in $$stage}" >&2; \
	[ $$status -ne 0 ] || status=3 ;; \
	esac; \
	fi; \
	rm -f "$$archive"; \
	$(IT_DOWN) || exit 3; exit $$status

matrix: image
	$(MATRIX_RECIPE)

cell: image
	$(MATRIX_RECIPE)

# The benchmark of the fix's per-call overhead on the Compose stack (ticket 4c.1, #16;
# `python -m eoa.harness.bench`, the entrypoint's `bench` role): 5 repetitions of 200
# payments.charge calls for each fix value none, client, server and both, with no fault, through
# the tools the worker binds. The recipe names no count: the
# counts are the benchmark's own, so `make bench` is always the whole benchmark. It follows
# the rules of `matrix` above.
# A stack of its own, eoa-bench-<IT_ID>, built from this tree and removed whatever the
# outcome; the commit is the checkout's (COMMIT_TARGETS), and the stack must run the image
# whose id its runner was given (IT_SAME_IMAGE).
# One directory per execution, BENCH_OUT/<prefix>/, and a prefix is used once: a prefix whose
# directory is there already is refused before a stack starts, with status 2. The benchmark
# writes its files in the runner's tmpfs, under its own prefix; tar writes that directory to a
# file of the host, which is unpacked into a fresh directory, BENCH_OUT/<prefix>.unplaced.*,
# beside the execution's and on its file system. Only a copy that holds a bench.csv that is
# not empty is a result (the benchmark writes that file last): its files then move under
# BENCH_OUT/<prefix>/, which `mkdir` makes and so never finds there, bench.csv last. A
# directory of that name made meanwhile is never written into: the recipe ends with 3 and
# names where this benchmark's copy is kept whole.
# Nothing is copied after a benchmark that failed: it wrote no bench.csv, and what it left in
# the runner is no result. The recipe then ends with the benchmark's status.
# Before a stack starts, the project's containers, then its networks and its volumes, are
# listed, and a project that has some is refused with status 3 and the `make it-down` that
# removes them, as for `matrix`. SIGHUP, SIGINT and SIGTERM run `stopped`: it removes the
# archive, names the copy that was unpacked and not yet moved, takes the stack down and ends
# with 128 plus the signal's number.
# Status of the recipe: the benchmark's (1: the measurement failed, a call that failed or a
# ledger without one charge per timed call, and nothing else; 2: it could not be carried out;
# 70: an error of its own), 2 for a prefix used already or a stack that does not run the image
# whose id its runner was given, 3 (the project has containers, networks or volumes already,
# the stack did not start, the benchmark could not be copied, or something of the stack
# remains), or 129, 130 or 143 after a signal.
BENCH_OUT ?= experiments/bench
BENCH_RUNS := /tmp/eoa-harness/experiments/bench
bench: IT_PROJECT = eoa-bench-$(IT_ID)
bench: LEFTOVER_STATUS = 3

BENCH_RUN = $(COMPOSE) exec -T runner /app/docker/entrypoint.sh bench --prefix "$$prefix"
# The benchmark's directory in the runner, unpacked into a fresh directory beside the execution's.
BENCH_STAGE = $(COMPOSE) exec -T runner tar -C $(BENCH_RUNS) -cf - "$$prefix" > "$$archive" && \
	mkdir -p "$(BENCH_OUT)" && \
	stage="$$(mktemp -d "$(BENCH_OUT)/$$prefix.unplaced.XXXXXX")" && \
	tar -C "$$stage" -xf "$$archive"
# Move what was unpacked under the prefix: 0 when all of it is in place and the fresh
# directory is gone, 4 when the prefix's directory was there already and nothing moved, 1
# otherwise.
BENCH_PLACE = place() { \
	if [ -e "$$out" ]; then \
	echo "bench: $$out is there already: it is not overwritten; a prefix is used once: this benchmark is kept whole in $$stage; take another RUN_PREFIX" >&2; \
	return 4; fi; \
	if [ ! -s "$$stage/$$prefix/bench.csv" ]; then \
	echo "bench: the copy holds no bench.csv, or an empty one: it is no result" >&2; \
	return 1; fi; \
	mkdir "$$out" || return 1; \
	for item in "$$stage/$$prefix"/*; do \
	[ "$$(basename "$$item")" = bench.csv ] || mv "$$item" "$$out/" || return 1; \
	done; \
	mv "$$stage/$$prefix/bench.csv" "$$out/bench.csv" && rmdir "$$stage/$$prefix" "$$stage"; \
	}; place
BENCH_STOPPED = stopped() { trap '' HUP INT TERM; \
	echo "bench: stopped by SIG$$2: the benchmark is not a result, and $(IT_PROJECT) is taken down" >&2; \
	[ -z "$$archive" ] || rm -f "$$archive"; \
	if [ -n "$$stage" ] && [ -d "$$stage" ]; then \
	echo "bench: what was unpacked and not yet moved under $$out is kept in $$stage" >&2; fi; \
	( $(IT_DOWN) ) || echo "bench: $(IT_PROJECT) was not taken down whole: take it down with: make it-down IT_PROJECT=$(IT_PROJECT)" >&2; \
	exit $$1; }; \
	trap 'stopped 129 HUP' HUP; trap 'stopped 130 INT' INT; trap 'stopped 143 TERM' TERM
# No recursive $(MAKE), as in `it`. The archive is a temporary file, removed in every case.
BENCH_RECIPE = status=0; prefix="$(RUN_PREFIX)"; \
	[ -n "$$prefix" ] || prefix="$$(date -u +%Y%m%dT%H%M%SZ)"; \
	out="$(BENCH_OUT)/$$prefix"; \
	if [ -e "$$out" ]; then \
	echo "bench: $$out is there already; a prefix is used once, and names one execution: take another RUN_PREFIX" >&2; \
	exit 2; fi; \
	there="$$(docker ps -a $(LEFTOVER_FILTER))" || { \
	echo "bench: the containers of $(IT_PROJECT) could not be listed: no stack is started" >&2; exit 3; }; \
	if [ -n "$$there" ]; then \
	echo "bench: $(IT_PROJECT) has containers already: a benchmark is still going, or a stopped one left them; nothing is started on them. If none runs, take it down with: make it-down IT_PROJECT=$(IT_PROJECT)" >&2; \
	exit 3; fi; \
	networks="$$(docker network ls $(LEFTOVER_FILTER))" && volumes="$$(docker volume ls $(LEFTOVER_FILTER))" || { \
	echo "bench: the networks and volumes of $(IT_PROJECT) could not be listed: no stack is started" >&2; exit 3; }; \
	left=""; \
	for each in $$networks; do left="$$left network $$each,"; done; \
	for each in $$volumes; do left="$$left volume $$each,"; done; \
	if [ -n "$$left" ]; then \
	echo "bench: $(IT_PROJECT) has no container but still has:$$left which a stopped benchmark left; nothing is started on them. If none runs, remove them with: make it-down IT_PROJECT=$(IT_PROJECT)" >&2; \
	exit 3; fi; \
	archive=""; stage=""; $(BENCH_STOPPED); \
	archive="$$(mktemp "$${TMPDIR:-/tmp}/eoa-bench.XXXXXX")" || exit 3; \
	{ $(IT_UP); } || status=3; \
	if [ $$status -eq 0 ]; then { $(IT_SAME_IMAGE); } || status=2; fi; \
	if [ $$status -eq 0 ]; then \
	$(BENCH_RUN) || status=$$?; \
	if [ $$status -eq 0 ]; then \
	placed=0; \
	if { $(BENCH_STAGE); }; then $(BENCH_PLACE) || placed=$$?; else placed=1; fi; \
	if [ $$placed -ne 0 ]; then \
	echo "bench: the benchmark was not copied whole to $$out$${stage:+; what was unpacked is in $$stage}" >&2; \
	status=3; fi; \
	else \
	echo "bench: the benchmark ended with status $$status: it wrote no bench.csv, and nothing is copied" >&2; \
	fi; \
	fi; \
	rm -f "$$archive"; \
	$(IT_DOWN) || exit 3; exit $$status

bench: image
	$(BENCH_RECIPE)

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

# A gate stage needs BuildKit, which `docker buildx` drives: the cache-only output and
# `RUN --network=none` are unknown to the legacy builder, whose own failure does not say so.
# So each gate first asks for the plugin, and without it fails here, naming what is missing
# (#88; docs/testing.md gives the versions the gates were run with). Docker's own error stays
# on stderr above the message.
# NEED_BUILDX takes who needs it, where to read more and the status: 1 for a gate; 3 for an image
# target, and so for `matrix` and `bench`, where 3 says that no stack was started and 1 is the
# harness's own.
NEED_BUILDX = docker buildx version > /dev/null || { \
	echo "$(1) BuildKit with the buildx plugin, and \`docker buildx version\` failed: install or enable docker buildx ($(2))" >&2; \
	exit $(3); }
THE_TIERS := docs/testing.md, The Tiers
README_START := README.md, Start the Application
GATE_BUILDKIT = $(call NEED_BUILDX,gate-$(1): the host gates need,$(THE_TIERS),1)

# Internal: called by gate-lint.
gate-check:
	@$(call GATE_BUILDKIT,check)
	$(call GATE_BUILD,check)

gate-unit:
	@$(call GATE_BUILDKIT,unit)
	$(call GATE_BUILD,unit)

gate-lint: lint $(GATE_CHECK)

# Internal: called by test_command of .agents/config.json (the Quality Gate and the stop gate).
gate-test: test $(GATE_UNIT)

# The unit role enforces the threshold (pyproject.toml's fail_under); coverage-threshold first
# fails when fail_under is not coverage_threshold of .agents/config.json, the one it must equal.
# Internal: called by coverage_command of .agents/config.json (the Quality Gate).
coverage: coverage-threshold $(GATE_UNIT)

COVERAGE_PIN := import json, sys, tomllib; \
	threshold = json.load(open('.agents/config.json'))['coverage_threshold']; \
	fail_under = tomllib.load(open('pyproject.toml', 'rb'))['tool']['coverage']['report']['fail_under']; \
	verdict = 'is' if fail_under == threshold else 'is not'; \
	print(f'coverage: pyproject.toml fail_under {fail_under} {verdict} coverage_threshold {threshold} (.agents/config.json)'); \
	sys.exit(fail_under != threshold)

# Internal: called by coverage.
coverage-threshold:
	python3 -c "$(COVERAGE_PIN)"

# Internal: called by gate-lint in GitHub Actions.
native-check-elsewhere:
	@echo "::notice title=Project lint (ADR 0010)::not run here: GITHUB_ACTIONS is set and this job has no Docker; eoa CI job native runs it on the three runner classes: bash docker/entrypoint.sh check"

# Internal: called by gate-test and coverage in GitHub Actions.
native-unit-elsewhere:
	@echo "::notice title=Project tests and coverage (ADR 0010)::not run here: GITHUB_ACTIONS is set and this job has no Docker; eoa CI job native runs them on the three runner classes: bash docker/entrypoint.sh unit"

# eoa-llm, the application's model service (ADR 0012, Section 9; docs/testing.md, The Model
# Service). It is built on a machine with network access. The maintainer decides who builds it; no
# gate and no CI job does. The build's arguments are the pins of docker/llm/pins.env: pins.py
# refuses a pin that is not recorded, by its name and with the command that gives its value, before
# docker runs. The tag is the commit's, as eoa-app's. The two others speak to a server that is
# running already, at EOA_LLM_URL, and write under experiments/model/results/.
# Internal: typed after a change of a pin (docs/testing.md); names each that is not recorded.
llm-pins:
	python3 docker/llm/pins.py check --all

# Internal: typed for the model service alone (docs/testing.md); `build` makes both images.
llm-image:
	@python3 docker/llm/pins.py build-args > /dev/null
	@$(call NEED_BUILDX,llm-image: the image build needs,$(README_START),3)
	@python3 docker/image_inputs.py build "$(EOA_TAG)" "$(PULL_TRIES)" "$(PULL_WAIT)" llm

# The 75 texts of the café's barista, sent to the model service: the result table under
# experiments/model/results/ and whether the bar is met; no gate.
llm-eval-orders:
	python3 experiments/model/evaluate_orders.py

# What the model service serves of a past request, under experiments/model/results/; no gate.
# Internal: typed once per model image, for ADR 0012's evidence (docs/testing.md).
llm-retention:
	python3 experiments/model/retention.py

# --- The application (ADR 0012) --------------------------------------------------------------
# The shop: the application's stack, deploy/compose.app.yaml, as project eoa-app-<IT_ID>; its page
# is at http://127.0.0.1:<EOA_APP_PORT>. The maintainer decides who runs these targets: no CI job
# does (ADR 0011), and no agent on its own.
# `build` makes an image only when what it is built from has changed; `up` builds both the same way
# first, and `restart` the application's alone (docker/image_inputs.py, #246). While Postgres runs,
# no start replaces it, so the accounts, which it keeps in memory, stay: `up` replaces the services
# whose image has changed, and `restart` the four of the application, always. `down` removes
# everything.
# The password of the stack's Postgres is made at the first start from /dev/urandom, 64
# hexadecimal digits, and written to APP_ENV, which its owner alone can read, in a directory that
# holds a .gitignore of `*`, written before the password. It is never printed and is no argument
# of a command: Compose reads it with --env-file, and one the caller's shell exports is taken
# out, as Compose would prefer it. A second start keeps it, so a running stack and its accounts
# are kept too; it goes with the stack, which holds nothing without its containers.
# A start that fails is left as it is, for its logs. `down` needs neither the password's file
# nor a tag: Compose only asks that both be set.
APP_SECRETS ?= .eoa-app
EOA_APP_PORT ?= 8000
APP_ENV = $(APP_SECRETS)/$(IT_PROJECT).env
# For a command that a message prints, inside double quotes: a directory of the caller's own is
# named in it.
APP_SECRETS_NAMED = $(if $(filter-out .eoa-app,$(APP_SECRETS)), APP_SECRETS=\"$(APP_SECRETS)\")
APP_COMPOSE = docker compose -p $(IT_PROJECT)
APP_FILE = -f deploy/compose.app.yaml
up restart status logs down: IT_PROJECT = eoa-app-$(IT_ID)
down: COMPOSE = EOA_PG_PASSWORD=unused EOA_TAG=$(or $(EOA_TAG),unused) $(APP_COMPOSE) $(APP_FILE)

# Asked before anything is built: Docker without its Compose plugin fails here, not after the
# builds. The project's name in it changes nothing; every Compose command is written one way.
APP_NEEDS_COMPOSE = $(APP_COMPOSE) version > /dev/null || { \
	echo "$@: the application needs Docker's Compose plugin (v2), and \`$(APP_COMPOSE) version\` failed: install or enable it ($(README_START))" >&2; \
	exit 1; }
APP_BUILD = python3 docker/image_inputs.py build "$(EOA_TAG)" "$(PULL_TRIES)" "$(PULL_WAIT)"
APP_PLAN = python3 docker/image_inputs.py plan $@ "$(EOA_TAG)" "$(EOA_APP_PORT)" "$(IT_PROJECT)" "$(APP_ENV)"
# Starts what `plan` names: the images' tag, the port, then the options and the services.
# The 900 s bound each wait of Compose, not the whole start. Keep them above the time in which
# Docker calls a service unhealthy (its start period and its checks, deploy/compose.app.yaml): a
# wait that reaches its limit may end without an error, and the address would then be printed for
# a stack that is not healthy. docker/tests/test_app_compose.py holds this (ADR 0012, Section 11).
APP_START = set -- $$plan; tag="$$1"; port="$$2"; shift 2; \
	env -u EOA_PG_PASSWORD -u DOCKER_DEFAULT_PLATFORM EOA_TAG="$$tag" EOA_APP_PORT="$$port" \
	$(APP_COMPOSE) --env-file "$(APP_ENV)" $(APP_FILE) up --detach --wait --wait-timeout 900 "$$@" || { \
	echo "$@: $(IT_PROJECT) did not become healthy, and is left as it is. Read why with: make logs IT_ID=$(IT_ID)" >&2; \
	echo "$@: then remove it with: make down IT_ID=$(IT_ID)" >&2; exit 1; }; \
	echo "app: open http://127.0.0.1:$$port in a browser"; \
	echo "app: stop and remove it with: make down IT_ID=$(IT_ID)"

build:
	@$(call NEED_BUILDX,build: the image builds need,$(README_START),3)
	@$(APP_BUILD)

# Before the builds, what else a start needs and a build does not show, or only at its end (#189):
# both plugins, a Docker that answers and is recent, enough CPUs and memory, a free port, and a
# directory for the password that is not another user's, as `sudo make up` leaves one (#198).
# docker/machine.sh asks, and says what is missing.
up:
	@$(APP_NEEDS_COMPOSE)
	@$(call NEED_BUILDX,up: the image builds need,$(README_START),3)
	@sh docker/machine.sh "$(IT_PROJECT)" "$(EOA_APP_PORT)" "$(IT_ID)" "$(APP_SECRETS)" "$(APP_ENV)"
	@$(APP_BUILD)
	@plan="$$($(APP_PLAN))" || exit 1; \
	( umask 077 && mkdir -p "$(APP_SECRETS)" && printf '*\n' > "$(APP_SECRETS)/.gitignore" && \
	if [ ! -s "$(APP_ENV)" ]; then \
	password="$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"; \
	if [ "$${#password}" -ne 64 ]; then \
	echo "up: no password could be made from /dev/urandom: nothing is started" >&2; exit 1; fi; \
	new="$$(mktemp "$(APP_SECRETS)/new.XXXXXX")" && \
	printf 'EOA_PG_PASSWORD=%s\n' "$$password" > "$$new" && mv "$$new" "$(APP_ENV)"; fi ) || exit 1; \
	echo "up: starting; the first start can take several minutes on a slow disk"; \
	$(APP_START)

# The plan comes first here: a shop that does not run is refused before anything is built.
restart:
	@$(APP_NEEDS_COMPOSE)
	@$(call NEED_BUILDX,restart: the image builds need,$(README_START),3)
	@plan="$$($(APP_PLAN))" || exit 1; \
	$(APP_BUILD) app || exit 1; \
	echo "restart: the application's services are replaced; the model service and Postgres go on as they are (\`make up\` replaces the model service when its files have changed)"; \
	$(APP_START)

status:
	@$(APP_COMPOSE) ps --all
	@$(if $(EOA_TAG),python3 docker/image_inputs.py status "$(EOA_TAG)")

logs:
	@$(APP_COMPOSE) logs --tail 200$(if $(SERVICE), "$(SERVICE)")

# Internal: the old name of `up`, typed from ADR 0012 and earlier notes.
app-up: up

# Internal: the old name of `down`, typed from ADR 0012 and earlier notes.
app-down: down

# The password's directory goes with the last password (#198): one that a start with sudo made
# would stop every later start without it. Only what a start makes is removed, the password's
# file and the .gitignore of `*`, and the directory only when nothing else is in it: rmdir, never
# rm -r. What keeps it is said, with what to do. Without the rights to remove the password, the
# recipe fails, and says what was removed before and what was not. Once the directory is empty,
# that it stays is no failure: it is a link, whose target is not this project's, or rmdir may not
# remove it, for example from a parent of another user. A new.XXXXXX of a start that was cut short
# is kept and named as any other file: the start of another IT_ID may be writing it now.
down:
	@$(IT_DOWN)
	@dir="$(APP_SECRETS)"; \
	if { [ -d "$$dir" ] && ! { [ -w "$$dir" ] && [ -x "$$dir" ]; }; } || \
	! rm -f "$(APP_ENV)"; then \
	echo "down: $(IT_PROJECT) is removed, with its accounts and its payments, but not its password: this user cannot open $$dir and write to it, and an earlier start with sudo most likely made it. Remove that too with: sudo make down IT_ID=$(IT_ID)$(APP_SECRETS_NAMED)" >&2; \
	exit 1; fi
	@echo "down: $(IT_PROJECT) is removed, with its accounts, its payments and its password"
	@dir="$(APP_SECRETS)"; dir="$${dir%"$${dir##*[!/]}"}"; kept=""; other=""; \
	[ -d "$$dir" ] || exit 0; \
	if [ ! -r "$$dir" ]; then \
	echo "down: $$dir is kept: this user cannot list what is in it. If the directory is to go too, make it readable and run the same command again"; exit 0; fi; \
	for each in "$$dir"/* "$$dir"/.[!.]* "$$dir"/..?*; do \
	[ -e "$$each" ] || [ -L "$$each" ] || continue; \
	name="$${each##*/}"; \
	case "$$name" in \
	.gitignore) [ "$$(cat "$$each")" = "*" ] || other="$${other:+$$other, }$$each" ;; \
	eoa-app-*.env) kept=yes; name="$${name%.env}"; \
	echo "down: $$dir is kept: it still holds the password of $$name, which this removes with its application: $${SUDO_USER:+sudo }make down IT_ID=$${name#eoa-app-}$(APP_SECRETS_NAMED)" ;; \
	*) other="$${other:+$$other, }$$each" ;; \
	esac; \
	done; \
	if [ -n "$$other" ]; then kept=yes; \
	echo "down: $$dir is kept: it still holds $$other, which \`make down\` does not remove. If the directory is to go too, move that away and run the same command again"; fi; \
	[ -z "$$kept" ] || exit 0; \
	rm -f "$$dir/.gitignore" || exit 1; \
	if [ -L "$$dir" ]; then why="it is a link"; else why="$$(rmdir "$$dir" 2>&1)" && exit 0; fi; \
	left="$$(ls -A "$$dir/")" && [ -z "$$left" ] || { echo "$$why" >&2; exit 1; }; \
	echo "down: $$dir is left, empty: $$why. If a start cannot use it, name another directory with APP_SECRETS=<directory>"
# --- End of the application ------------------------------------------------------------------

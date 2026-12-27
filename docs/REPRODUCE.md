# Reproduce the Experiment

One script, `scripts/reproduce.sh`, shows the problem and the fix on your machine, and checks the published numbers. It runs on Linux (x86_64 or arm64) with Docker, and needs no Python, make, jq or uv: whatever is Python runs inside the project's image.

Run every command from the top of this directory, as your normal user and without `sudo`. Each level below stands on its own, and the first three are enough to see the result.

| Level | Command | What you see | Time |
|---|---|---|---|
| 0 | `check` | whether this machine has what the rest needs | to be measured |
| 0 | `load`, or `build` | the project's image on this machine | to be measured |
| 1 | `demo` | one crash without the fix, which charges the card twice, and with it, which charges it once | to be measured |
| 1 | `verify` | the published tables, computed again from the published runs | to be measured |
| 2 | `smoke` | 24 new runs of 8 cells, compared with the published results | to be measured |
| 2 | `cell sync/none/T4` | 30 new runs of one cell, compared the same way | to be measured |
| 3 | `full` | all 2160 runs of the 72 cells, compared the same way | to be measured; about 1.2 hours on arm64 and 2.1 on x86_64 by the estimate below |

The times marked "to be measured" come with the clean-room check of the release (#22): nobody has timed the script on a clean machine yet, so no time is stated here. The estimate for `full` is a calculation: 2160 runs at the mean time of a run without the fix in CI, 1.97 s on arm64 and 3.44 s on x86_64, without the ten starts of the stack.

In the outputs below, `<...>` stands for what differs between two machines or two runs. Docker's own lines on starting and stopping containers are left out.

## Level 0: Prepare

```sh
sh scripts/reproduce.sh check
```

```text
ok       docker: Docker Engine <version> answers
ok       compose: Docker Compose <version>
ok       machine: <architecture>, <n> CPUs, <n> MB of memory
ok       disk: 10 GB or more are free at <directory>
ok       commit: <commit>, from the file COMMIT
next     image: eoa-app:<commit> is not here yet: run `load`, or `build`
check: this machine can run the experiment
```

A line that starts with `missing` names what is not there and how to add it. The script needs Docker Engine 24 or later, its Compose plugin (version 2), 2 CPUs, 4 GB of memory and 10 GB of free disk. In a Git checkout the commit's line ends with `from Git`. Once the image is there, its line reads `ok       image: eoa-app:<commit> is here`.

```sh
sh scripts/reproduce.sh load
```

This loads the image from `images/eoa-app-<architecture>.tar.gz`, beside or inside this directory, without the network. When there is no such file, it pulls the released image that the file `IMAGE` names by its digest. Its last line starts with `load: eoa-app:<commit> is here`. When there is neither, build the image from source, which needs the network and Docker's buildx plugin:

```sh
sh scripts/reproduce.sh build
```

Its last line is `build: eoa-app:<commit> is built from this tree`. The image pins one build of Postgres, which PostgreSQL's main package repository removes when a newer one comes out. When that has happened, the script says so and builds again from PostgreSQL's archive.

## Level 1: See the Problem and the Fix

```sh
sh scripts/reproduce.sh demo
```

```text
demo: starting the stack and making two runs

The agent's task: charge a customer's card once, then send one email. In both runs the
agent's process is killed just after the payment service has charged the card, before the
agent has saved that it did. It is then started again and finishes its task. Each line below
is one row of a service's ledger: a call the service carried out.

1. Without the fix
   payments.charge  row <id>, no key
   payments.charge  row <id>, no key
   email.send       row <id>, no key
   The restarted agent did not know that the card was charged, and charged it again.

2. With the fix
   payments.charge  row <id>, with a key
   email.send       row <id>, with a key
   The restarted agent found the charge under its key in its log, and did not repeat it.

The files of both runs are in out/<time>
demo: as expected: 2 charges without the fix, 1 with it
```

The payment service is a stand-in that runs on your machine: no real card is charged and no email is sent. The two runs are the first ones of the cells `sync/none/T4` and `sync/both/T4` of the experiment. Beside each `ledger.csv`, `events.jsonl` shows the crash and the restart, and `verdict.json` the checker's judgement.

```sh
sh scripts/reproduce.sh verify
```

```text
digests: 16 of 16 files are the ones SHA256SUMS lists
arm64: 2160 runs give 72 cells: 0 differ from the published table
amd64: 2160 runs give 72 cells: 0 differ from the published table
arm64 and amd64: 72 cells: 0 differ between the two
benchmark arm64: 4000 times give 4 rows: 0 differ from the published table
benchmark amd64: 4000 times give 4 rows: 0 differ from the published table
verify: the published numbers follow from the published runs
```

`verify` reads the files in `experiments/results/` and starts no stack: it needs Docker and the image, and no network. It computes every column of both tables again from one row per run, and the benchmark's percentiles from its raw times. A cell that differs is named on a line of its own, with the value in the table and the value from its runs, and the exit status is then 1. What it does not show is that the published rows are what the runs did: only new runs show that, which is levels 2 and 3.

## Level 2: Run Part of the Experiment

```sh
sh scripts/reproduce.sh smoke
```

The harness first prints its own lines for the 24 runs, whose times differ. The output then ends with:

```text
w1/exit/none/T5: same: a duplicate in 3 of 3 runs here, in 30 of 30 published
w1/async/none/T3: same: a duplicate in 3 of 3 runs here, in 30 of 30 published
w1/async/none/T5: same: a duplicate in 0 of 3 runs here, in 0 of 30 published
w1/async/client/T4: same: a duplicate in 0 of 3 runs here, in 0 of 30 published
w1/async/server/T4: same: a duplicate in 0 of 3 runs here, in 0 of 30 published
w1/async/both/T4: same: a duplicate in 0 of 3 runs here, in 0 of 30 published
w1/sync/none/none: same: a duplicate in 0 of 3 runs here, in 0 of 30 published
w1/sync/none/T4: same: a duplicate in 3 of 3 runs here, in 30 of 30 published
agree: 8 of 8 cells are as published
The runs are in out/<time>
smoke: as published
```

A cell is `<durability>/<fix>/<fault>`: durability `exit`, `async` or `sync`; fix `none`, `client`, `server` or `both`; fault `none`, `T2`, `T3`, `T4`, `T5` or `T6`. To run all 30 runs of one:

```sh
sh scripts/reproduce.sh cell sync/none/T4
```

The output ends with:

```text
w1/sync/none/T4: same: a duplicate in 30 of 30 runs here, in 30 of 30 published
agree: 1 of 1 cells are as published
The runs are in out/<time>
cell sync/none/T4: as published
```

The comparison is of counts (duplicates, missing effects, wrong beliefs, restarts and failed runs), never of times, which depend on the machine. A cell that is not as published reads `DIFFERS`, with both counts, and the exit status is then 1.

## Level 3: Run the Whole Experiment

```sh
sh scripts/reproduce.sh full
```

This makes the 2160 runs in ten parts, each on a stack of its own, and says `full: part <n> of 10` before each. The output ends with one line for each of the 72 cells, then:

```text
agree: 72 of 72 cells are as published
The runs are in out/<time>
full: as published
```

## Clean Up

Each command removes its containers itself, also after an error or Ctrl-C. After a power cut, or to be sure:

```sh
sh scripts/reproduce.sh clean
```

```text
clean: nothing of eoa-grader is left
clean: the image stays: `clean --images` removes it too
clean: the runs in ./out stay: they are yours
```

`clean` names each thing it removes: the containers and networks of the Compose project `eoa-grader`, and the container `eoa-grader-files`. `sh scripts/reproduce.sh clean --images` also removes the image `eoa-app:<commit>`. Nothing else of your Docker is touched. The runs are in `./out`, belong to your user, and are removed with `rm -r out`.

## What the Script Touches

- **Files**: it writes only to `./out`, in the directory it is called from, and to a temporary directory it removes. `./out` is the one directory it shares with a container, with Docker's `:z` option, so that it also works where SELinux is on.
- **Network**: only `load`, when it pulls the image, and `build` use it. The stack's network is internal, and no port is opened.
- **The commit**: it names the image, and every run records it. It comes from the file `COMMIT` at the top of this directory (40 hexadecimal digits), or from Git in a checkout. When neither says it, the script stops.

The exit status is 0 when all went well, 1 when a result is not as published, and 2 when a command could not be carried out, with the reason on the last lines.

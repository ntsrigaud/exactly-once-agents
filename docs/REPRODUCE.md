# Reproduce the Experiment

One script, `scripts/reproduce.sh`, shows the problem and the fix on your machine, and checks the published numbers. It runs on Linux (x86_64 or arm64) with Docker, and needs no Python, make, jq or uv: whatever is Python runs inside the project's image.

Run every command from the top of this directory, as your normal user and without `sudo`. Each level below stands on its own, and the first three are enough to see the result.

If you unpacked the submitted archive with GNU tar, it may have printed many lines such as `Ignoring unknown extended header keyword 'LIBARCHIVE.xattr.com.apple.provenance'`: they are harmless, and name extended attributes of the Mac that packed it.

| Level | Command | What you see | Time |
|---|---|---|---|
| 0 | `check` | whether this machine has what the rest needs | not known yet |
| 0 | `load` | the project's image, from a file or the network | not known yet |
| 0 | `build` | the same image, built from source | CI: 45 to 65 s on arm64, 3 to 9 minutes on x86_64 |
| 1 | `demo` | one crash without the fix, which charges the card twice, and with it, which charges it once | calculated, the two runs alone: about 3 s on arm64, 7 s on x86_64 |
| 1 | `verify` | the published tables, computed again from the published runs | CI: less than 20 s on arm64; x86_64 not known yet |
| 2 | `smoke` | 24 new runs of 8 cells, compared with the published results | CI: 45 to 55 s on arm64; calculated: 75 to 95 s on x86_64 |
| 2 | `cell sync/none/T4` | 30 new runs of one cell, compared the same way | calculated, the runs alone: about 50 s on arm64, 110 s on x86_64 |
| 3 | `full` | all 2160 runs of the 72 cells, compared the same way | CI: about 53 minutes on arm64, 2 hours and 5 minutes on x86_64 |
| | `app` | the web application, in your browser | see The Application |
| | `clean` | what a stopped command left, removed | not known yet |

**No time here was measured with this script on a grader's machine.** The test of the submitted package on 2026-12-31 (#22) was of the web application, not of the experiment's commands, and gave no time for this table. On 2027-01-01 `load` and then `demo` ran from that package on a ThinkPad X270 (x86_64) and ended as expected, but the whole time of either was not measured (#23). What the times above rest on:

- **CI** marks a time read from the project's CI runs, on the self-hosted machines that CI used until 2027-01-01. They build the image without Docker and run the whole stack in one container, so the time Docker takes to start and remove the stack's five containers is in no figure. In the `demo` of 2027-01-01 Docker showed them healthy after 27.4 to 33.8 s; the time to remove them is not known yet. `demo`, `smoke` and `cell` do that once, `full` ten times.
- `build` is the range of the build step in six CI runs of 2026-12-27 (52111321094, 52111874830, 52113148362, 52115245123, 52115386984 and 52116807108); it depends most on the network. `smoke` is the range of the step that makes the same 24 runs, in the same six. `verify` is the time of all the script's integration tests together, of which it is a part: 15 and 19 s in the runs 52113148362 and 52116807108. `full` is the sum of the ten parts of the published matrix (CI runs 51881692998 and 51883138572), which CI ran side by side and the script runs one after the other.
- **Calculated** marks a multiplication: `demo` and `cell` are the number of runs times the median time of a run of that cell in the published tables, and `smoke` on x86_64 is 24 runs at the 3.2 to 3.9 s that a run took in the published matrix.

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

A line that starts with `missing` names what is not there and how to add it. The script needs Docker Engine 24 or later, its Compose plugin (a version 2 whose `up` has `--wait-timeout`), 2 CPUs, 4 GB of memory and 10 GB of free disk. A Docker that runs with `userns-remap` is not supported, because your files in `./out` would belong to another user. In a Git checkout the commit's line ends with `from Git`. Once the image is there, its line reads `ok       image: eoa-app:<commit> is here`.

```sh
sh scripts/reproduce.sh load
```

This loads the image from `images/eoa-app-<architecture>.tar.gz`, beside or inside this directory, without the network. When there is no such file, it pulls the released image that the file `IMAGE` names by its digest. Its last line starts with `load: eoa-app:<commit> is here`. When the file holds the image of another commit, the script says which, how to remove it, and whether the right image was here already. When there is neither, build the image from source, which needs the network and Docker's buildx plugin:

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

The agent's task: charge a customer's card once, then send one email. Each line that starts
with payments.charge or email.send is one row of that service's ledger: a call it carried out.

In both runs the agent's process is killed just after the payment service has charged the card
and answered, before the agent's checkpoint of that step is saved. The process is then started
again, repeats the step from its last checkpoint, and finishes its task.

1. Without the fix
   payments.charge  row <id>, no key
   payments.charge  row <id>, no key
   email.send       row <id>, no key
   Nothing told the restarted agent that the card was charged: it charged the card again.

2. With the fix
   payments.charge  row <id>, with a key
   email.send       row <id>, with a key
   The agent had written the charge's result in its intent log before the crash. After the
   restart it found that record, used it, and did not pay again.

The files of both runs are in out/<time>
demo: as expected: 2 charges without the fix, 1 with it
```

The payment service is a stand-in that runs on your machine: no real card is charged and no email is sent. The two runs are the first ones of the cells `sync/none/T4` and `sync/both/T4` of the experiment. Beside each `ledger.csv`, `events.jsonl` shows the crash and the restart, and `verdict.json` the checker's judgement. When the runs end otherwise, the script shows their rows without these explanations, and its last line starts with `demo: NOT as expected`.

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

## The Application

The web application, a small coffee shop, is no part of the experiment and is not needed for it. One command starts it, also from the submitted archive, which has no Git history: the commit comes from the file `COMMIT`.

```sh
sh scripts/reproduce.sh app
```

The output ends with:

```text
app: open http://127.0.0.1:8000 in a browser
app: stop and remove it with: sh scripts/reproduce.sh app stop
```

It needs more than the experiment does: Docker Engine 25 or later with the Buildx plugin, 4 CPUs, about 8 GB of memory and 15 GB of free disk. It uses the project's image that is there, or else loads or builds it. Then it builds the model service, which downloads a language model of 2.1 GB: [README.md](../README.md) says how long a first start took. The model is Qwen2.5-3B-Instruct, whose licence, the Qwen RESEARCH LICENSE AGREEMENT, allows research and evaluation only. The archive holds neither the model nor the model service.

What to do in the shop is in [README.md](../README.md), from "Ask the Barista, Then Order" on. When another program uses port 8000, start it with `EOA_APP_PORT=9000 sh scripts/reproduce.sh app`. When you are done:

```sh
sh scripts/reproduce.sh app stop
```

This removes the containers with every account, order and payment, and the password of the application's database. The images stay until `clean --images`.

## Clean Up

Each command but `app` removes its containers itself, also after an error or Ctrl-C. After a power cut, or to be sure, and only when no other command of the script is running, because `clean` would end it:

```sh
sh scripts/reproduce.sh clean
```

```text
clean: nothing of eoa-grader is left
clean: the image stays: `clean --images` removes it too
clean: the runs in ./out stay: they are yours
```

`clean` names each thing it removes: the containers and networks of the Compose project `eoa-grader`, and the containers `eoa-grader-files` and `eoa-grader-lock`. It needs Compose only when that project is there; without Compose it still removes the two containers, then says that the project is there and ends with 2. `sh scripts/reproduce.sh clean --images` also removes the image `eoa-app:<commit>`, the application's `eoa-llm:<commit>` and, when there is a file `IMAGE`, the released image it names by its digest. After a `build`, Docker keeps its build cache, which the script does not touch. Nothing else of your Docker is touched. The runs are in `./out`, belong to your user, and are removed with `rm -r out`.

## What the Script Touches

- **Files**: it writes only to `./out`, in the directory it is called from, and to a temporary directory it removes. `app` also keeps the password of its database in `.eoa-app`, in this directory, until `app stop`. `./out` is the one directory it shares with a container, with Docker's `:z` option, so that it also works where SELinux is on. A `.gitignore` in it keeps the runs out of `git status` in a checkout.
- **One command at a time**: `demo`, `verify`, `smoke`, `cell`, `full` and `app` first make the container `eoa-grader-lock`, which is never started, and remove it at their end. While it is there, a second one ends at once with status 2 and touches nothing.
- **Network**: only `load`, when it pulls the image, `build` and `app` use it. The network of the experiment's stack is internal, and no port is opened. `app` opens one port, on `127.0.0.1` alone.
- **The commit**: it names the image, and every run records it. It comes from the file `COMMIT` at the top of this directory (40 hexadecimal digits), or from Git in a checkout. When neither says it, the script stops.

The exit status is 0 when all went well, 1 when a result is not as published, and 2 when a command could not be carried out, with the reason on the last lines. A command that is stopped ends with more than 128: 130 after Ctrl-C. When its output is cut short before the command has finished writing, as by `| head -1`, the status is not 0, and its containers are removed all the same.

# exactly-once-agents
Measuring and fixing duplicate tool effects after crashes in LLM agent runtimes

An AI agent that crashes just after it charged a card, and is started again, can charge the card a second time. This project measures how often that happens in an agent built on LangGraph, and fixes it: the agent keeps its own record of each payment, and the payment service recognises a payment it has already made. In our experiment every run with this crash paid twice without the fix, and none did with it; an online coffee shop shows the same on a single order.

## The Application

You buy coffee in a small shop on your own machine. You type what you would like, and a language model fills your basket; or you add the products by hand. Code sets every price, and nothing is charged until you have checked the order and paid. An agent then charges the card and sends the receipt.

A second page, **Operations**, is for the person who runs the shop. There you make the agent crash just after a payment, or lose the payment's reply, with the fix off or on. Then you see step by step what the agent did, and what the customer paid.

It runs in six containers on one machine: the web application, the model service, the agent host, a payment service, an email service and Postgres. No real card is charged, no real email is sent and nothing is delivered: the two services only record what they are asked to do.

Each user has an account with a password, and is asked for consent before anything is stored. What you type goes to no other machine, since the model runs in the stack. What is stored, what protects it and what does not is in [docs/guide-traceability.md](docs/guide-traceability.md).

## If You Have the Submitted Archive

The archive `eoa-submission-<version>.tar.gz` holds everything: the program, its data, the tests and their results, the report, the design and the video or its address. `CONTENTS.md` in it says where each of them is. It has no Git history and needs none.

These instructions are for Linux, on x86_64 or arm64. Windows and Podman are not supported. You need:

- For the experiment: Docker Engine 24 or later with the Compose plugin (v2), 2 CPUs, 4 GB of memory and 10 GB of free disk.
- For the web application: Docker Engine 25 or later, the Buildx plugin too, 4 CPUs, about 8 GB of memory and 15 GB of free disk.
- Nothing else: no GPU, no account, no key, and no Python, make or Git.

Unpack it, and run every command below in its directory, as your normal user:

```sh
tar -xzf eoa-submission-*.tar.gz
cd eoa-submission-*/
sha256sum --check --quiet SHA256SUMS
sh scripts/reproduce.sh check
```

The third command prints nothing when every file is whole. The last one says what your machine lacks, if anything, and how to add it.

### The Application

```sh
sh scripts/reproduce.sh app
```

```text
app: open http://127.0.0.1:8000 in a browser
app: stop and remove it with: sh scripts/reproduce.sh app stop
```

**The first start downloads a language model**, Qwen2.5-3B-Instruct, of 2.1 GB. It took 65 min 42 s on a laptop with an i7-7500U that was busy with other work, most of it the download, which shows no progress. The model is not in the archive. Its licence, the Qwen RESEARCH LICENSE AGREEMENT, allows research and evaluation only. Then go on with [Order With the Assistant](#4-order-with-the-assistant) below. To stop the application and remove what it stored:

```sh
sh scripts/reproduce.sh app stop
```

### The Experiment

First get the project's image. `load` takes it from the directory `images/` when the archive has one, and otherwise downloads the released image; `build` makes the same image from source instead.

```sh
sh scripts/reproduce.sh load
```

<!-- image digest -->

**Level 1** shows one crash without the fix and with it:

```sh
sh scripts/reproduce.sh demo
```

```text
The files of both runs are in out/<time>
demo: as expected: 2 charges without the fix, 1 with it
```

and computes the published numbers again from the published runs:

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

**Level 2** makes new runs of a part of the experiment and compares them with the published ones, 24 runs or the 30 of one cell:

```sh
sh scripts/reproduce.sh smoke
```

```text
agree: 8 of 8 cells are as published
The runs are in out/<time>
smoke: as published
```

```sh
sh scripts/reproduce.sh cell sync/none/T4
```

```text
w1/sync/none/T4: same: a duplicate in 30 of 30 runs here, in 30 of 30 published
agree: 1 of 1 cells are as published
The runs are in out/<time>
cell sync/none/T4: as published
```

**Level 3** makes all 2160 runs again, which takes an hour or more:

```sh
sh scripts/reproduce.sh full
```

```text
agree: 72 of 72 cells are as published
The runs are in out/<time>
full: as published
```

`<time>` stands for the time of your run. Each output is the end of what the command prints; the whole of it, and how long each level takes, is in [docs/REPRODUCE.md](docs/REPRODUCE.md). `sh scripts/reproduce.sh clean --images` removes the images again.

## Start the Application

With the submitted archive, use the command above instead. This section is for a copy made with Git. Its steps 4 to 6, and what follows step 7, are for both.

One command in a terminal starts the application, and one stops it. The first start downloads a language model of 2.1 GB: plan about an hour for it, or more on a slow connection. The model's licence allows research and evaluation only.

### 1. What You Need

- A Linux machine, x86_64 or arm64, with at least 4 CPUs and about 8 GB of memory for Docker. No GPU is needed.
- Docker Engine 25 or later, with the Buildx plugin and the Compose plugin (v2), which some installations leave out. [Docker's instructions](https://docs.docker.com/engine/install/) install all three.
- `git`, `make` and `python3`. On Ubuntu and Debian, `sudo apt install git make python3` installs them.
- The network, for the first start.
- 15 GB of free disk space where Docker keeps its images. A first start used about 11 GB on the i7-7500U laptop named at the end.

Get the project with git, not as a ZIP file, since the start reads the version from git. Run all later commands in its folder:

```sh
git clone https://github.com/ntsrigaud/exactly-once-agents.git
cd exactly-once-agents
```

### 2. Check Docker

```sh
docker version
docker buildx version
docker compose version
```

The first command must show a part called `Server`, whose Engine has version 25 or later. Each of the two others prints a version when its plugin is there. If the first one ends with an error instead:

- **It cannot connect to Docker.** Docker is not started. Run `sudo systemctl start docker`.
- **"permission denied".** You are not allowed to use Docker without `sudo`. Write `sudo` before every `docker` and `make` command on this page.

**Use `sudo` for every `make` command of the application, or for none.** The start keeps a password in a file that only the user who made it can open. To change from one to the other, run `sudo make down` first.

### 3. Start It

Close other programs first, also what runs in the background: **a build or a CI job can keep the assistant from answering in time.** Then run:

```sh
make up
```

It checks Docker and your machine first, and stops with a message before it downloads anything when something is missing. A warning about memory does not stop it. Then it downloads, builds and starts. You see many lines from Docker, and among the last ones these:

```text
up: starting; the first start can take several minutes on a slow disk
app: open http://127.0.0.1:8000 in a browser
app: stop and remove it with: make down IT_ID=local
```

How long it takes, as measured on the machines named at the end:

- **The first start**: 65 min 42 s on the i7-7500U laptop, which was busy with CI jobs, with the version before the shop. The longest part is the download of the model. It shows no progress, so a step that seems to stand still is most likely this one.
- **A start once everything is built**: 100.7 seconds on the i5-6300U laptop and 46.8 seconds on the Mac. The version before the shop took 44 to 57 seconds on the i5-6300U laptop, and 209 seconds on the i7-7500U laptop, from a hard disk. A part of it goes to one short request that each start sends to the model, so that your own first request is answered sooner.

### 4. Order With the Assistant

Three orders show the whole project. The first one goes well.

1. Open `http://127.0.0.1:8000` in a browser on the same machine.
2. Under **Create an account**, make up a username in lower-case letters and a password of at least 12 characters. Read what is stored, tick **I have read this and I agree** and press **Create the account**.
3. Under **Tell the assistant what you would like**, press **Use the example**, then **Add it to my basket**. The assistant reads "Two bags of dark roast and a mug, please". This took 4.4 seconds on an Apple laptop. A slower machine needs longer: 8 to 95 seconds for each order read on the i5-6300U laptop named at the end. The application waits at most 180 seconds.
4. **Your basket** now holds two bags of **Lantern Dark Roast** and one **Hearth Stoneware Mug**, for $41.00. Under **Email address for the receipt**, type a made-up address such as `customer@example.org`, and press **Review my order**.
5. **Check your order** shows what you are about to pay. Press **Pay $41.00**. A payment took about 2 seconds on the same laptop.

The shop says **Paid**, and **Your card statement** has one line.

### 5. The Agent Crashes, With the Fix Off

1. Press **Operations** at the top of the shop. The page opens in another tab.
2. Under **1. Choose what happens to the next order**, choose **Fix off** and **The agent crashes just after the payment**.
3. Go back to the tab of the shop. This time fill the basket by hand: under **Our products**, press **Add** beside **Hearth Stoneware Mug**. The address is still there. Press **Review my order**, then **Pay $12.00**.

The shop says **You paid twice**: $24.00 instead of $12.00. **Your card statement** has two lines for this order, the second one with the words "charged again for the same order".

The Operations tab says why, under **3. One order, step by step**. The card was charged and the agent crashed before it had saved that. It was started again, did not know of the payment, and paid again.

### 6. The Same Crash, With the Fix On

1. On the Operations page, choose **Fix on**, and again **The agent crashes just after the payment**, since a failure is for one order only.
2. In the shop, buy the same mug again: **Add**, **Review my order**, **Pay $12.00**. From **Review my order** until you pay, the red **You paid twice** of the order before is still shown below, with the words "This is an earlier order, not your latest one."

The shop says **Paid**: the card was charged once. The agent crashed all the same. On the Operations page, **4. The same failure with the fix off and on** shows the two orders side by side, with a mark at the **first difference**, step 5:

- With the fix off: "The card was charged again for the same order."
- With the fix on: "The agent found the result of the payment in its own record and did not pay again."

**2. What the orders cost, and what was charged** counts it all: 3 orders and 4 charges. The orders cost $65.00, and the customer paid $77.00.

If you like, do the same two orders with the other failure, **The payment's reply is lost**. The agent does not crash then; it only never hears that it has paid.

### 7. Stop It

```sh
make down
```

This does the same as the `make down IT_ID=local` that the start printed. It removes the containers with every account, order and payment. The two images stay, so the next start is quicker. To remove your account alone, use **Delete my account** at the end of the shop's page, from about a minute after your last payment.

### After a Change

This part is for a copy made with Git alone. `make` lists the commands. While the shop runs, these need no stop:

```sh
make restart
make status
make logs SERVICE=web
```

`make restart` builds the application only if its files have changed, then replaces its four services. The model and Postgres go on running, so the accounts, orders and payments stay; an order that is being paid at that moment is cut off. It leaves the model as it is, even when the model's files have changed: `make up` builds and replaces both, each only when its files have changed, and also keeps the accounts. `make status` lists the containers and says whether each image is up to date, and `make logs` prints the latest lines, of one service when you name it.

### If the Application Runs on Another Machine

The page can be opened only on the machine that runs it. If you reach that machine with SSH, run this on the computer you sit at, with your own user and machine name, and leave it open:

```sh
ssh -L 8000:127.0.0.1:8000 user@machine
```

Then open `http://127.0.0.1:8000` on your computer. Both ports must be the same, because the application refuses any other. If 8000 is in use on your computer, start the application with `make up EOA_APP_PORT=9000`, or from the submitted archive with `EOA_APP_PORT=9000 sh scripts/reproduce.sh app`, and write 9000 in both places and in the address.

### If It Does Not Work

Running `make up` again is safe. It keeps the steps that were finished; only a download of the model that broke off starts from the beginning.

With the submitted archive, use `sh scripts/reproduce.sh app` for `make up`, and `sh scripts/reproduce.sh app stop` for `make down`. Its messages start with `app:` or `reproduce:` and have other words, but what to do is the same.

| What you see | What to do |
|---|---|
| `up: Docker does not answer (its own error is above).` The error above says that it cannot connect | Start Docker (step 2), then run the command again |
| The same message, and the error above says "permission denied" | Use `sudo` for every command (step 2) |
| `pull: ... was not pulled in 5 tries, and nothing is built.` or `fetch: ... was not downloaded in 10 tries`, or another download that fails | Check the network, then run the command again |
| `up: port 8000 of 127.0.0.1 is in use by another program.` | Run the command that the message gives, with `sudo` before it if you use `sudo`. The page is then at the new port |
| `up: ... did not become healthy, and is left as it is.` | Run `make down`, close other programs and start again. More causes are in [docs/testing.md](docs/testing.md), The Application |
| `... comes from the environment: unset it` | Your shell exports the setting that the message names. Run `unset` with that name, and give the value with the command, as in `make up EOA_APP_PORT=9000` |
| `The assistant took too long to answer. Please try again.` | Add the products by hand: that needs no model. Before you ask the assistant again, wait a few minutes, since the model may still be busy with the text that was given up, and close what else is running |
| The assistant finds no order in your text | It is a small model and sometimes declines a clear order. Write it in other words, or add the products by hand |

### Where It Has Run

- **The shop on arm64**, a Mac with Docker Desktop, at commit `44287e6`: steps 4 to 6 above, with the charges they name, and the [recorded run](docs/app/recorded-run.md) of four orders, each of the two failures with the fix off and on. Each failure charged twice with the fix off and once with it on.
- **The shop on x86_64**, the i5-6300U laptop below, at the same commit: the application started, and the assistant read six orders of six correctly. No payment of the shop was made there.
- **The version before the shop**, in which a user typed one payment, ran on a Mac too, and on x86_64: two laptops with Ubuntu 26.04.1, an Intel Core i5-6300U with 7.1 GiB of memory and an i7-7500U with 7.2 GiB. On all three, the crash charged twice with the fix off and once with it on. While the i7-7500U was busy with CI jobs, its first three requests to the model were not answered in time; with those jobs paused, the next three were.

The details are in [docs/testing.md](docs/testing.md), Where the Application Has Run.

## Where to Read More

- [RESULTS.md](RESULTS.md): the experiment's results, 4,320 runs on two architectures, and what was not measured.
- [docs/integrating-the-fix.md](docs/integrating-the-fix.md): how to add the fix to your own agent.
- [docs/REPRODUCE.md](docs/REPRODUCE.md): one script that runs the experiment again and checks the published numbers.
- [docs/app/recorded-run.md](docs/app/recorded-run.md): a recorded run of the whole application with the real model.
- [docs/guide-traceability.md](docs/guide-traceability.md): each requirement of the course's guide, with the files and tests that meet it.
- [docs/adr/README.md](docs/adr/README.md): the decisions, each with its reasons. [ADR 0007](docs/adr/0007-fix-protocol-intent-log-and-server-dedup.md) is the fix, [ADR 0012](docs/adr/0012-application-accounts-consent-and-live-model.md) the application and [ADR 0013](docs/adr/0013-the-shop.md) the shop.
- [docs/testing.md](docs/testing.md): the tests, and the commands of the experiment.
- [docs/CONTEXT.md](docs/CONTEXT.md): the words this project uses.

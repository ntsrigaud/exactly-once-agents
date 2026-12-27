# exactly-once-agents
Measuring and fixing duplicate tool effects after crashes in LLM agent runtimes

An agent that crashes just after it charged a card, and is started again, can charge the card a second time. This project measures how often that happens in an agent built on LangGraph, and fixes it with a key for each step, a log of what the agent meant to do, and services that recognise a repeated request. An experiment measures it over many runs, and a web application shows it on one payment.

## The Application

You type a payment in plain words, such as "Charge 12.50 dollars and send the receipt to customer@example.org". A small language model reads it, code checks the model's answer against your words, and the page shows the amount and the address. Nothing is charged until you confirm. You can then have the agent crash on purpose just after the charge, and count the charges with the fix off (two) and with the fix on (one).

It runs in six containers on one machine: the web application, the model service, the agent host, a payment service, an email service and Postgres. No real card is charged and no real email is sent: the two services only record them.

Each user has an account with a password, and is asked for consent before anything is stored. Your request goes to no other machine, since the model runs in the stack. You can delete your account with everything recorded for it. What is stored, what protects it and what does not is in [docs/guide-traceability.md](docs/guide-traceability.md).

An amount must be written once, in digits, in dollars or cents: `$12.50`, `1,250.00 USD`, `15 bucks`, `250 cents`. Anything else, such as `-$5`, `5 euros`, `12,50` or `five dollars`, is refused with a sentence that says what to write.

## Start the Application

One command in a terminal starts the application, and one stops it. The first start downloads a language model of 2.1 GB: plan about an hour for it, or more on a slow connection. The model's licence allows research and evaluation only.

### 1. What You Need

- A Linux machine or a Mac with at least 4 CPUs and about 8 GB of memory for Docker. No GPU is needed.
- Docker Engine 25 or later, with the Buildx plugin and the Compose plugin (v2), which some installations leave out. [Docker's instructions](https://docs.docker.com/engine/install/) install all three.
- `git`, `make` and `python3`. On Ubuntu and Debian, `sudo apt install git make python3` installs them; on a Mac, `xcode-select --install` does.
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

- **It cannot connect to Docker.** Docker is not started. On Linux, run `sudo systemctl start docker`. On a Mac, open Docker Desktop.
- **"permission denied".** You are not allowed to use Docker without `sudo`. Write `sudo` before every `docker` and `make` command on this page.

**Use `sudo` for every `make` command of the application, or for none.** The start keeps a password in a file that only the user who made it can open. To change from one to the other, run `sudo make app-down` first.

### 3. Start It

Close other programs first, also what runs in the background: **a build or a CI job can make every request time out.** Then run:

```sh
make app-up
```

It checks Docker and your machine first, and stops with a message before it downloads anything when something is missing. A warning about memory does not stop it. Then it downloads, builds and starts. You see many lines from Docker, and among the last ones these:

```text
app-up: starting; the first start can take several minutes on a slow disk
app: open http://127.0.0.1:8000 in a browser
app: stop and remove it with: make app-down IT_ID=local
```

How long it takes:

- **The first start**: 65 min 42 s on the i7-7500U laptop, which was busy with CI jobs. The longest part is the download of the model. It shows no progress, so a step that seems to stand still is most likely this one.
- **A start once everything is built**: 44 to 57 seconds on the i5-6300U laptop, and 209 seconds on the i7-7500U laptop, from a hard disk. Between 20 and 34 seconds of it go to one short request that each start sends to the model, so that your own first request is answered sooner.

### 4. Make a Payment

1. Open `http://127.0.0.1:8000` in a browser on the same machine.
2. Under **Create an account**, make up a username in lower-case letters and a password of at least 12 characters. Read what is stored, tick the box and press **Create the account**.
3. Press **Use an example**, then **Read my request**. On the two laptops the first answer took between 9 and 117 seconds. The application waits at most 180 seconds for it, which was not enough while one of them was busy.
4. The page shows the amount and the address. Press the button that starts with **Confirm**.
5. The result says **Charged once**. No real card is charged.

To see what the project is about, ask for the payment again, and choose **Fix off** and **Crash the agent** before you confirm: the result is **Charged twice**. Then ask for it once more. The page keeps your last choices, so only choose **Fix on** and leave the crash as it is: the result is **Charged once**.

### 5. Stop It

```sh
make app-down
```

This does the same as the `make app-down IT_ID=local` that the start printed. It removes the containers with every account and payment. The two images stay, so the next start is quicker.

### If the Application Runs on Another Machine

The page can be opened only on the machine that runs it. If you reach that machine with SSH, run this on the computer you sit at, with your own user and machine name, and leave it open:

```sh
ssh -L 8000:127.0.0.1:8000 user@machine
```

Then open `http://127.0.0.1:8000` on your computer. Both ports must be the same, because the application refuses any other. If 8000 is in use on your computer, start the application with `make app-up EOA_APP_PORT=9000`, and write 9000 in both places and in the address.

### If It Does Not Work

Running `make app-up` again is safe. It keeps the steps that were finished; only a download of the model that broke off starts from the beginning.

| What you see | What to do |
|---|---|
| `app-up: Docker does not answer (its own error is above).` The error above says that it cannot connect | Start Docker (step 2), then run the command again |
| The same message, and the error above says "permission denied" | Use `sudo` for every command (step 2) |
| `pull: ... was not pulled in 5 tries, and nothing is built.` or `fetch: ... was not downloaded in 10 tries`, or another download that fails | Check the network, then run the command again |
| `app-up: port 8000 of 127.0.0.1 is in use by another program.` | Run the command that the message gives, with `sudo` before it if you use `sudo`. The page is then at the new port |
| `app-up: ... did not become healthy, and is left as it is.` | Run `make app-down`, close other programs and start again. More causes are in [docs/testing.md](docs/testing.md), The Application |
| `The assistant took too long to answer. Please try again.` | Nothing was charged. Wait a few minutes before you press **Read my request** again, since the model may still be busy with the request that was given up. If it fails again, close what else is running, run `make app-down`, then `make app-up`, and create an account again |

### Where It Has Run

The whole application ran on arm64 (a Mac with Docker Desktop, commit `10111e1`) and on x86_64 (two laptops with Ubuntu 26.04.1, an Intel Core i5-6300U with 7.1 GiB of memory and an i7-7500U with 7.2 GiB). On all three, the crash demonstration charged twice with the fix off and once with it on.

On the laptops, the first request after a start did not always succeed:

- At commit `5669c1c` it timed out on both, at 60 seconds, the limit then.
- With the longer wait and the request at the start, it was read correctly on the first try in 7 starts (commits `a02c5df`, `68f8fa6` and `71e766b`). In one more, at `5eab2da`, the i7-7500U laptop was busy with CI jobs, and the first three requests timed out. With those jobs paused, the next three were read in 57.7, 6.0 and 6.2 seconds.
- One start, at `a02c5df`, failed on a busy hard disk; the application waits longer for the disk since.

The details are in [docs/testing.md](docs/testing.md), Where the Application Has Run.

## Where to Read More

- [docs/guide-traceability.md](docs/guide-traceability.md): each requirement of the course's guide, with the files and tests that meet it.
- [docs/app/recorded-run.md](docs/app/recorded-run.md): one recorded run of the application with the real model.
- [docs/testing.md](docs/testing.md): the tests, and the commands of the experiment.
- [docs/adr/README.md](docs/adr/README.md): the decisions, each with its reasons. [ADR 0012](docs/adr/0012-application-accounts-consent-and-live-model.md) is the application's.
- [docs/CONTEXT.md](docs/CONTEXT.md): the words this project uses.

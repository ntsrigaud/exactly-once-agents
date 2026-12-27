# exactly-once-agents
Measuring and fixing duplicate tool effects after crashes in LLM agent runtimes

An agent that crashes just after it charged a card, and is started again, can charge the card a second time. This project measures how often that happens in an agent built on LangGraph, and fixes it with a key for each step, a log of what the agent meant to do, and services that recognise a repeated request. An experiment measures it over many runs, and a web application shows it on one payment.

## The Application

You type a payment in plain words, such as "Charge 12.50 dollars and send the receipt to customer@example.org". A small language model reads it, code checks the model's answer against your words, and the page shows the amount and the address. Nothing is charged until you confirm. You can then have the agent crash on purpose just after the charge, and count the charges with the fix off (two) and with the fix on (one).

It runs in six containers on one machine: the web application, the model service, the agent host, a payment service, an email service and Postgres. No real card is charged and no real email is sent: the two services only record them.

Each user has an account with a password, and is asked for consent before anything is stored. Your request goes to no other machine, since the model runs in the stack. You can delete your account with everything recorded for it. What is stored, what protects it and what does not is in [docs/guide-traceability.md](docs/guide-traceability.md).

An amount must be written once, in digits, in dollars or cents: `$12.50`, `1,250.00 USD`, `15 bucks`, `250 cents`. Anything else, such as `-$5`, `5 euros`, `12,50` or `five dollars`, is refused with a sentence that says what to write.

## Start the Application

It needs a Linux machine or a Mac with Docker, `make`, `git` and `python3`, at least 4 CPUs and about 8 GB of memory for Docker, and no GPU. It also needs free disk space where Docker keeps its images: the model's weights alone are 2.1 GB, and the rest of the two images comes on top of that. The whole application has been run on arm64 only. On x86_64 the model service alone has been tried, on a laptop with an Intel Core i5-6300U: it gave the same counts of right answers and refusals as on arm64, but a reply took up to 53 seconds, and the application waits for one at most 60. On a machine that slow, a request can end with "The assistant took too long to answer. Please try again." Nothing is charged then.

Docker needs two plugins, which some installations leave out: the Buildx plugin, without which the images cannot be built, and the Compose plugin (v2). Your user must also be allowed to use Docker. Each of these two commands prints a version when its plugin is there:

```sh
docker buildx version
docker compose version
```

From the top of a checkout:

```sh
make app-up
```

The command builds the two images, starts the stack and waits until it is healthy. The first build needs the network and downloads the model's weights, about 2.1 GB, whose licence allows research and evaluation only. The page is then at `http://127.0.0.1:8000`, on this machine alone; `make app-up EOA_APP_PORT=9000` publishes it on another port. To stop the application and remove its containers, networks, volumes, accounts and payments:

```sh
make app-down
```

How it is built and tested, and what to do when it does not start, is in [docs/testing.md](docs/testing.md), The Application.

## Where to Read More

- [docs/guide-traceability.md](docs/guide-traceability.md): each requirement of the course's guide, with the files and tests that meet it.
- [docs/app/recorded-run.md](docs/app/recorded-run.md): one recorded run of the application with the real model.
- [docs/testing.md](docs/testing.md): the tests, and the commands of the experiment.
- [docs/adr/README.md](docs/adr/README.md): the decisions, each with its reasons. [ADR 0012](docs/adr/0012-application-accounts-consent-and-live-model.md) is the application's.
- [docs/CONTEXT.md](docs/CONTEXT.md): the words this project uses.

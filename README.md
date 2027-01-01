# exactly-once-agents
Measuring and fixing duplicate tool effects after crashes in LLM agent runtimes

An AI agent that crashes just after it charged a card, and is started again, can charge the card a second time. This project measures how often that happens in an agent built on LangGraph, and fixes it: the agent keeps its own record of each payment, and the payment service recognises a payment it has already made. In our experiment every run with this crash paid twice without the fix, and none did with it; an online café shows the same on a single order.

See it in the [demonstration video](https://youtu.be/pDyNkzvmQEY) (9:36), or read the report in [docs/submission/](docs/submission/README.md).

## The Application

You order in a small online café on your own machine. It sells drinks, pastries, coffee beans and gear. You can tell the barista, a language model, what you are in the mood for, or what you want to order; or you add the products by hand. Code chooses the products that fit a wish and sets every price. Nothing is charged until you press Pay. An agent then charges the card and sends the receipt.

![The café's first page: the question What are you in the mood for? with one field to type in and three examples to press; below it the menu, with buttons to narrow it and the drawings of its first five drinks](docs/app/cafe-storefront.png)

A second page, **Operations**, is for the person who runs the shop. There you make the agent crash just after a payment, or lose the payment's reply, with the fix off or on. Then you see step by step what the agent did, and what the customer paid.

It runs in six containers on one machine: the web application, the model service, the agent host, a payment service, an email service and Postgres. No real card is charged, no real email is sent and nothing is delivered: the two services only record what they are asked to do.

Each user has an account with a password, and is asked for consent before anything is stored. What you type goes to no other machine, since the model runs in the stack. What is stored, what protects it and what does not is in [docs/guide-traceability.md](docs/guide-traceability.md).

## If You Have the Submitted Archive

The archive `eoa-submission-<version>.tar.gz` holds everything: the program, its data, the tests and their results, the report with the design, and the video or its address. `CONTENTS.md` in it says where each of them is. It has no Git history and needs none.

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

**The first start downloads a language model**, Qwen2.5-3B-Instruct, of 2.1 GB. It took 65 min 42 s on a laptop with an i7-7500U that was busy with other work, most of it the download, which shows no progress. The model is not in the archive. Its licence, the Qwen RESEARCH LICENSE AGREEMENT, allows research and evaluation only. Then go on with [Ask the Barista, Then Order](#4-ask-the-barista-then-order) below. To stop the application and remove what it stored:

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

Close other programs first, also what runs in the background: **a build or a CI job can keep the barista from answering in time.** Then run:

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
- **A later start, with the model already downloaded**: 83.6 seconds on the ThinkPad X270, and 45.9 seconds on the MacBook with both images built. A part of it goes to one short request that each start sends to the model, so that your own first request is answered sooner.

### 4. Ask the Barista, Then Order

First you order something as a customer, and all goes well. Then you buy a mug four times, and each time something goes wrong with the payment.

1. Open `http://127.0.0.1:8000` in a browser on the same machine.
2. Under **Create an account**, make up a username in lower-case letters and a password of at least 12 characters. Read what is stored (**Read the full text** opens all of it), tick **I have read this and I agree** and press **Create the account**.
3. Make a wish. Under **What are you in the mood for?**, press the example **Something warm, not too strong, under $5**. After some seconds the barista shows what fits: Harbour Flat White for $4.60, Siesta Decaf Latte for $4.70 and Garden Mint Tea for $3.50. Three labels below say what was understood: **hot**, **mild** and **up to $5.00**. Press one to remove it, if it is wrong. In a low window, scroll the talk to see the labels: the field stays below it. Your basket is still empty.
4. Refuse something. Below the same answer, press **No caffeine**. The flat white goes, and what stays is Siesta Decaf Latte for $4.70 and Garden Mint Tea for $3.50. Above the field you now read "Left out for now:" and the label **no caffeine**. The barista keeps to it until you press that label. (At another time you can also type such a thing, for example `no milk please`. Here it would change the next steps. **New talk**, above the messages, begins the talk again and leaves the basket as it is.)

   ![The barista's answer after No caffeine was pressed: the Siesta Decaf Latte and the Garden Mint Tea, each with a picture, its price, its reason and a button to add it; below them the labels hot, mild and up to $5.00, and above the field the words Left out for now with the label no caffeine](docs/app/cafe-barista.png)

5. Fill the basket. Press **Add** at the **Siesta Decaf Latte**. It comes with whole milk, and the small list on its card offers other milks. The barista says what it has added, and asks if you would like anything with it.
6. Press **Something sweet**. You see Sunrise Croissant for $3.40 and Dune Ginger Cookie for $2.90. Now answer in your own words: type `two of the cookies` and press **Send**. The barista knows what it has just shown you, and adds two of the **Dune Ginger Cookie**.
7. Press **That’s all**. The basket opens at the side, with one latte and two cookies. You can still change the milk and the quantities. Type a made-up address such as `customer@example.org` under **Email address for the receipt**.
8. Press **Pay $10.50** once. The shop pays the order only if it is just what you saw. Otherwise it shows you the order and asks again.

The shop says **Paid**. Press **Done**, then **Orders** at the top: **Your card statement** has one line, $10.50. Press **Close**.

The barista read both texts right in [our measurement](experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261231T030420Z.md), but it can still get one wrong. Then press **Undo** and add the products from the menu, or go on with another basket: only the sums change.

### 5. The Agent Crashes, With the Fix Off

1. Press **Operations** at the end of the shop's page. It opens in another tab.
2. Under **1. Choose what happens to the next order**, choose **Fix off** and **The agent crashes just after the payment**.
3. Go back to the tab of the shop. Under **Menu**, find the **Hearth Stoneware Mug** and press its **Add**.
4. Press **Basket** at the top. The address is still there. Press **Pay $12.00** once.

The shop says **You paid twice**: $24.00 instead of $12.00, for one mug and one press.

![The shop after the crash with the fix off: at the side a red box says You paid twice, and below it that the card was charged twice for this one order, $24.00 instead of $12.00; under it the button See what happened](docs/app/cafe-paid-twice.png)

Press **See what happened**. The Operations tab opens this order under **3. One order, step by step**, which tells it: the card was charged, and the agent crashed before it had saved that. It was started again, did not know of the payment, and paid again. In the shop, **Your card statement** marks the second charge of the mug's order with "charged again for the same order".

### 6. The Same Crash, With the Fix On, Then a Lost Reply

1. On the Operations page, choose **Fix on**, and again **The agent crashes just after the payment**: a failure is for one order only, while the fix stays as you set it.
2. In the shop, press **Done**, then **Orders**. At the order of the mug, press **Again**: the same mug is in the basket. Press **Pay $12.00**.

The shop says **Paid**. The agent crashed all the same, but the card was charged once. On the Operations page, **4. The same failure with the fix off and on** shows both orders side by side, with a mark at the **first difference**, step 5:

- With the fix off: "The card was charged again for the same order."
- With the fix on: "The agent found the result of the payment in its own record and did not pay again."

![The Operations page with the two orders of the mug side by side: on the left, with the fix off, You paid twice; on the right, with the fix on, Paid; below each the seven steps of the agent, with step 5 marked as the first difference](docs/app/cafe-operations.png)

Now do the same two orders with the other failure, **The payment's reply is lost**: first with **Fix off**, then with **Fix on**. This time the agent does not crash. It only never hears that it has paid. With the fix on, it asks: "The agent asked the payment service, found the earlier payment and did not pay again."

These are the four cases, each for one mug of $12.00:

| The fix | The failure | The shop says | Charges |
|---|---|---|---|
| Fix off | The agent crashes just after the payment | You paid twice | 2 |
| Fix on | The agent crashes just after the payment | Paid | 1 |
| Fix off | The payment's reply is lost | You paid twice | 2 |
| Fix on | The payment's reply is lost | Paid | 1 |

**2. What the orders cost, and what was charged** counts your first order too: 5 orders and 7 charges. The orders cost $58.50, and the customer paid $82.50.

### 7. Stop It

```sh
make down
```

This does the same as the `make down IT_ID=local` that the start printed. It removes the containers with every account, order and payment. The two images stay, so the next start is quicker. To remove your account alone, use **Delete my account** under **Orders** in the shop, from about a minute after your last payment.

### How a Wish Is Understood

You type "something warm, not too strong, under $5" and get three drinks. This happens in between:

1. **Your own words count first.** Code looks for words that it knows: "warm" means hot, "not too strong" means mild, and "under $5" is a highest price. When you refuse milk or caffeine, that wins over everything else.
2. **Then the keywords of the language model count.** The model reads the whole text. It says if this is a wish, an order or something else, and names a few keywords. They count only where your own words leave it open: when you say two things at once, or use none of the words that the code knows. The one exception is a "no" to milk or caffeine, which can count from the model too. Any other keyword for something you did not mention is left out.
3. **Code does the rest.** It chooses at most three products from the menu, writes every sentence and every reason you read, and takes the prices from the menu.

So the barista can misunderstand you, but it cannot show a product or a price of its own.

### What the Barista Can and Cannot Do

The barista is a small language model, Qwen2.5-3B-Instruct, that runs on your machine, and the code around it. The model reads what you typed and says what it means. It never sees a price of the menu, and only you can order and pay.

It was measured with 75 typed texts on a MacBook ([the table](experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261231T030420Z.md)). The results:

- It understood 23 of the 25 wishes, and read 9 of the 10 follow-ups exactly.
- It read 28 of the 30 plain orders exactly. The bar was 27, set before the first measurement ([ADR 0014](docs/adr/0014-the-cafe.md), Section 9).
- Code read two of the 28, after the model had failed on them. It was known before the measurement that the new rule for such orders helps with these two. Without them the result would be 26, as it was without the rule.
- It gave 2 wrong baskets, both with a note that asks the customer to check.
- None of the 10 texts that are no order, such as a refund, put anything into the basket.

What to know when you use it:

- **It sometimes declines a clear text**, for example "I don't want coffee, just something hot". Say it in other words, or add the products from the menu, which always works by hand.
- **It can misread you.** Look at the labels of a wish, and at the basket before you pay.
- **It says nothing about allergies**, and neither does the menu. The products are invented, and "no milk" is no advice for your health.
- **Its speed depends on the machine.** On the MacBook, which was busy with other work too, the median was about 2.1 seconds for a text. On the ThinkPad X270 the first two orders after a start took 8.3 and 16.4 seconds on 2026-12-29. On 2026-12-31, two orders there took about two and a half minutes each; why is not known. The application waits at most 180 seconds.

### After a Change

This part is for a copy made with Git alone. `make` lists the commands. While the shop runs, these need no stop:

```sh
make restart
make status
make logs SERVICE=web
```

`make restart` builds the application only if its files have changed, then replaces its four services. The model and Postgres go on running, so the accounts, orders and payments stay; an order that is being paid at that moment is cut off. On the MacBook, with the shop of version 0.3.0, the application was ready again after 12.1 seconds, and a second `make up` without a change took 3.2 seconds. It leaves the model as it is, even when the model's files have changed: `make up` builds and replaces both, each only when its files have changed, and also keeps the accounts. `make status` lists the containers and says whether each image is up to date, and `make logs` prints the latest lines, of one service when you name it.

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
| `The barista took too long to answer and may still be busy with that question. Wait some minutes before you ask again.` | Add the products by hand: that needs no model. Before you ask the barista again, wait a few minutes, since the model may still be busy with the text that was given up, and close what else is running |
| The barista does not understand a clear order or a wish | It is a small model and sometimes declines. Write it in other words, or add the products by hand |

### Where It Has Run

- **The café on arm64**, a MacBook with Docker Desktop, at commit `6bd2c96`: the [recorded run](docs/app/recorded-run.md) of four orders, each of the two failures with the fix off and on. The charges were 2, 1, 2 and 1. The page has changed since then. On the new page, at commit `336578a`, the same four cases were made by hand on the MacBook, with the same charges. What the recorded run still speaks for is in [docs/testing.md](docs/testing.md), The Recorded Run. The barista was measured on the same MacBook, at commit `87480d4`.
- **The package that was handed in, on x86_64**, a ThinkPad X270 (i5-6300U) with 7.1 GiB of memory, on 2026-12-31: the application of v0.4.0, commit `ac98dc9`, was started there from the package and used in Chrome on the MacBook, through an SSH tunnel. The same order of $64.50 was typed to the barista and paid twice, each time with a crash of the agent just after the payment. With the fix off the customer paid $129.00, and with it on $64.50. The barista read both orders correctly, but each answer took about two and a half minutes. A CI job was running on one of our x86_64 laptops at that time; which one was not checked, so the cause is not known.
- **The same package on arm64**, the MacBook, on the same day: v0.4.0 was started with `make up EOA_GIT_SHA=$(cat COMMIT)`, and four orders were paid in Chrome. With the crash, an order of $64.50 cost $129.00 with the fix off and $64.50 with it on. With the lost reply, an order of $3.50 cost $7.00 with the fix off and $3.50 with it on.
- **Two of the experiment's commands from that package.** On 2027-01-01 the maintainer ran `sh scripts/reproduce.sh load` and then `demo` on the ThinkPad X270. The released image was downloaded, and the demonstration ended as expected: 2 charges without the fix, 1 with it.
- **Not tested with the package**: a lost reply on x86_64; a machine with a fresh Docker Engine and a new user; the experiment's commands `check`, `smoke` and `verify`; any of its commands without the network; and, as far as we know, `sh scripts/reproduce.sh app` on a real machine. Which command started the application on the X270, how long that took, and whether the images and the model were there from before, was not recorded.
- **The café on x86_64 before that**, the same X270, on 2026-12-29 at commit `686a93f`: the application started, and the barista read two orders of two correctly. No payment was made in that start.
- **The shop of version 0.3.0**, at commit `44287e6`: on the MacBook, the same four orders with the same charges. On the X270, the application started, and the model read six orders of six correctly; no payment was made there.
- **The version before the shop**, in which a user typed one payment, ran on a Mac too, and on x86_64: two laptops with Ubuntu 26.04.1, the X270 and one with an i7-7500U and 7.2 GiB of memory. On all three, the crash charged twice with the fix off and once with it on. While the i7-7500U was busy with CI jobs, its first three requests to the model were not answered in time; with those jobs paused, the next three were.

The details are in [docs/testing.md](docs/testing.md), Where the Application Has Run.

## Where to Read More

- [docs/submission/README.md](docs/submission/README.md): what was handed in, with the final report and the address of the video.
- [RESULTS.md](RESULTS.md): the experiment's results, 4,320 runs on two architectures, and what was not measured.
- [docs/integrating-the-fix.md](docs/integrating-the-fix.md): how to add the fix to your own agent.
- [docs/REPRODUCE.md](docs/REPRODUCE.md): one script that runs the experiment again and checks the published numbers.
- [docs/app/recorded-run.md](docs/app/recorded-run.md): a recorded run of the whole application with the real model.
- [docs/guide-traceability.md](docs/guide-traceability.md): each requirement of the course's guide, with the files and tests that meet it.
- [docs/adr/README.md](docs/adr/README.md): the decisions, each with its reasons. [ADR 0007](docs/adr/0007-fix-protocol-intent-log-and-server-dedup.md) is the fix, [ADR 0012](docs/adr/0012-application-accounts-consent-and-live-model.md) the application, [ADR 0013](docs/adr/0013-the-shop.md) the shop and [ADR 0014](docs/adr/0014-the-cafe.md) the café with its barista.
- [docs/testing.md](docs/testing.md): the tests, and the commands of the experiment.
- [docs/CONTEXT.md](docs/CONTEXT.md): the words this project uses.

## License

Copyright 2026-2027 Neil Taison Rigaud. This project is under the [Apache License 2.0](LICENSE).

The language model that the build downloads, Qwen2.5-3B-Instruct, is not a part of this repository and has a licence of its own, the Qwen RESEARCH LICENSE AGREEMENT. It allows use for research and evaluation only: [docs/testing.md](docs/testing.md), The Model Service. The packages and the base images that the project uses keep their own licences.

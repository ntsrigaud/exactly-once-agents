# exactly-once-agents
Measuring and fixing duplicate tool effects after crashes in LLM agent runtimes

## Start the Application

The web application shows the result on one payment: type a request, confirm what the assistant understood, let the worker crash after the charge, and compare the charges with the fix off and on. No real money moves and no email is sent.

It needs a Linux machine or a Mac with Docker, Compose, `make`, `git` and `python3`, at least 4 CPUs and about 8 GB of memory for Docker, and no GPU. From the top of a checkout:

```sh
make app-up
```

The command builds the two images, starts the stack and waits until it is healthy. The first build needs the network and downloads the model's weights, about 2.1 GB, whose licence allows research and evaluation only. The page is then at `http://127.0.0.1:8000`, on this machine alone; `make app-up EOA_APP_PORT=9000` publishes it on another port. To stop the application and remove its containers, networks, volumes, accounts and payments:

```sh
make app-down
```

How it is built and tested, and what to do when it does not start, is in `docs/testing.md`, The Application.

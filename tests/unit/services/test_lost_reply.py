"""The `lost_reply` fault over a real socket (ticket 2.1, AC2; T3 of plan Section 4.3).

The service is served by uvicorn on 127.0.0.1 with the configuration the service process uses
(`eoa.services.server.config`), on a memory ledger, and called through `eoa.services.client`,
the HTTP client the runtime binds W1's tools to. The selected call must be committed, then fail
at the connection level, the one failure W1 retries (connection errors, never timeouts), so a
retry makes the duplicate T3 predicts.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator

import httpx
import pytest
import uvicorn

from eoa.services import contract, server
from eoa.services.app import create_app
from eoa.services.client import ServiceClient
from eoa.services.contract import Variants
from eoa.services.ledger import MemoryLedger

START_TIMEOUT_S = 10.0


class Running:
    """A service served by uvicorn in a thread of this process, until `stop`."""

    def __init__(self, name: str) -> None:
        self.ledger = MemoryLedger(contract.TOOLS[name])
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", 0))
        port = self.socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(server.config(create_app(name, self.ledger),
                                                   "127.0.0.1", port))
        self.thread = threading.Thread(target=self.server.run,
                                       kwargs={"sockets": [self.socket]}, daemon=True)

    def start(self) -> None:
        self.thread.start()
        started = threading.Event()
        for _ in range(int(START_TIMEOUT_S / 0.02)):
            if self.server.started:
                started.set()
                break
            started.wait(0.02)
        assert started.is_set(), "uvicorn did not start"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=START_TIMEOUT_S)
        self.socket.close()
        assert not self.thread.is_alive(), "uvicorn did not stop"


@pytest.fixture
def payments() -> Iterator[Running]:
    running = Running("payments")
    running.start()
    yield running
    running.stop()


def test_server_config_is_h11_on_asyncio_without_access_log() -> None:
    config = server.config(create_app("email", MemoryLedger("email.send")), "127.0.0.1", 8002)
    assert (config.http, config.loop, config.access_log) == ("h11", "asyncio", False)
    assert (config.host, config.port) == ("127.0.0.1", 8002)


def test_a_plain_call_replies_with_its_ledger_row(payments: Running) -> None:
    with ServiceClient(payments.url) as client:
        effect = client.call("r-1", {"amount_cents": 1250}, key="k-1")
    assert payments.ledger.effects("r-1") == [effect]


def test_lost_reply_commits_then_fails_the_call_at_the_connection(payments: Running) -> None:
    with ServiceClient(payments.url) as client:
        client.set_variants("r-1", Variants(fault="lost_reply", occurrence=1))
        with pytest.raises(httpx.TransportError) as caught:
            client.call("r-1", {"amount_cents": 1250})
        # A reset or a close with no reply, never a timeout: W1 retries exactly these.
        assert isinstance(caught.value, httpx.NetworkError | httpx.RemoteProtocolError)
        assert not isinstance(caught.value, httpx.TimeoutException)
        # The effect was committed before the connection was lost.
        assert payments.ledger.count("r-1") == 1
        # A retry is a new call: it is recorded again and replied to, the T3 duplicate.
        retried = client.call("r-1", {"amount_cents": 1250})
    assert payments.ledger.count("r-1") == 2
    assert payments.ledger.effects("r-1")[-1] == retried


def test_lost_reply_spares_the_other_runs(payments: Running) -> None:
    with ServiceClient(payments.url) as client:
        client.set_variants("r-1", Variants(fault="lost_reply"))
        client.call("r-2", {"amount_cents": 1})
    assert payments.ledger.count("r-2") == 1


def test_the_client_reads_back_and_reports_health(payments: Running) -> None:
    with ServiceClient(payments.url) as client:
        assert client.set_variants("r-1", Variants(readback="on")) == Variants(readback="on")
        effect = client.call("r-1", {"amount_cents": 3}, key="k-1")
        assert client.read_back("r-1", "k-1") == [effect]
        assert client.health() == {"service": "payments", "tool": "payments.charge",
                                   "status": "ok"}


def test_the_client_raises_on_an_http_error(payments: Running) -> None:
    with ServiceClient(payments.url) as client, pytest.raises(httpx.HTTPStatusError):
        client.call("r-1", {"amount_cents": -1})


def test_health_check_passes_on_a_healthy_service(payments: Running) -> None:
    assert server.health_check(payments.url) == 0


def test_health_check_fails_without_a_service() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert server.health_check(f"http://127.0.0.1:{port}", timeout_s=1.0) == 1

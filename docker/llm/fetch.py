"""Download one file, and go on after a connection that fails (#188): `fetch.py <url> <file>`.

docker/llm/Dockerfile runs it for the model's weights, about 2.1 GB. A try that fails is
followed by another, TRIES in all, which asks for the part of the file that is still missing. A
server that answers with the whole file, or with another part than the one asked for, never has
its bytes joined to those that are there.

It does not judge the file: the build compares its SHA-256 and its size with the pinned ones.
It ends with 0 when a server has sent all it announced, and with 1 after the last try.
Standard library only: it runs in the Python image, before anything is installed.
"""

from __future__ import annotations

import errno
import http.client
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TRIES = 10
WAIT_SECONDS = 10
# How long the connection may be silent, not how long the download may take: a slow line that
# still sends is never given up.
TIMEOUT_SECONDS = 60
CHUNK_BYTES = 64 * 1024


def download(url: str, path: Path) -> None:
    """One try: append what is missing of the file, or write it whole. OSError or HTTPException
    when it did not come to the end; what was received is kept for the next try."""
    have = path.stat().st_size if path.exists() else 0
    request = urllib.request.Request(url)
    if have:
        request.add_header("Range", f"bytes={have}-")
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        resumed = response.status == http.client.PARTIAL_CONTENT
        part = response.headers.get("Content-Range", "")
        if resumed and not part.startswith(f"bytes {have}-"):
            path.unlink(missing_ok=True)
            raise OSError(f"the server sent {part!r}, not the part from byte {have}")
        announced = response.headers.get("Content-Length")
        received = 0
        with path.open("ab" if resumed else "wb") as file:
            while chunk := response.read(CHUNK_BYTES):
                file.write(chunk)
                received += len(chunk)
    # A connection closed too early ends the loop as the end of the file does.
    if announced is not None and received < int(announced):
        raise OSError(f"the connection was closed after {received} of {announced} bytes")


def main(argv: list[str]) -> int:
    url, name = argv
    path = Path(name)
    for number in range(1, TRIES + 1):
        try:
            download(url, path)
            return 0
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                raise  # A full disk is no failed connection.
            if isinstance(error, urllib.error.HTTPError) and error.code == 416:
                path.unlink(missing_ok=True)  # Nothing follows what is there: start again.
            have = path.stat().st_size if path.exists() else 0
            print(
                f"fetch: try {number} of {TRIES} failed for {name}, with {have} bytes so far:"
                f" {type(error).__name__}: {error}",
                file=sys.stderr,
                flush=True,
            )
        if number < TRIES:
            time.sleep(WAIT_SECONDS)
    print(
        f"fetch: {name} was not downloaded in {TRIES} tries from {url}:"
        " check the network and run the same command again",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

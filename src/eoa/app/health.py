"""The Compose healthcheck of the web application: `python -m eoa.app.health`.

It asks `GET /health` on the container's own port and exits 0 on a 200, 1 otherwise. It is
standard library alone: it runs beside the application, inside its limits, every few seconds
while the application starts and every 30 s once it is healthy (deploy/compose.app.yaml).
The route is exempt from the `Host` allowlist, so the check does not depend on the published
port (ADR 0012, Section 3).
"""

from __future__ import annotations

import http.client
import os
import sys
from collections.abc import Mapping

PORT = 8000
TIMEOUT_S = 6.0


def main(env: Mapping[str, str]) -> int:
    port = int(env.get("EOA_APP_BIND_PORT") or PORT)
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=TIMEOUT_S)
    try:
        connection.request("GET", "/health")
        return 0 if connection.getresponse().status == 200 else 1
    except (OSError, http.client.HTTPException):
        return 1
    finally:
        connection.close()


if __name__ == "__main__":
    sys.exit(main(os.environ))

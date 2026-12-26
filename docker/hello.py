"""The hello-world run of eoa-app: reach Postgres and print what was reached (ADR 0009).

It connects with psycopg through the image's libpq5, using the libpq environment (`PGHOST`,
`PGPORT`, `PGUSER`, `PGDATABASE`), runs one query and prints one JSON line. The Compose
healthcheck of the runner service, `make image-check` and the all-in-one spike of
.github/workflows/eoa-ci.yml all run it; any failure exits non-zero.
"""

import json
import os
import sys

import psycopg


def main() -> int:
    with psycopg.connect(connect_timeout=5) as connection:
        # A SELECT without FROM returns exactly one row.
        server, user = connection.execute("SELECT version(), current_user").fetchall()[0]
        # Read while the connection is open: a closed one has no parameters.
        server_version = connection.info.parameter_status("server_version")
    print(
        json.dumps(
            {
                "hello": "postgres reached",
                "launcher": os.environ.get("EOA_LAUNCHER", "unset"),
                "uid": os.getuid(),
                "server": server,
                "server_version": server_version,
                "database_user": user,
                "libpq": psycopg.pq.version(),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

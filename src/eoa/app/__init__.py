"""The web application (ADR 0012): accounts, consent, sessions, ownership of runs, deletion; and
the shop's orders (ADR 0013).

A JSON API on FastAPI, served by uvicorn as the tool services are. Its modules:

- `consent`: the consent text and its version (Section 4);
- `passwords`: the rules of a username and a password, and the scrypt hash (Section 3);
- `sessions`: the session token, its stored hash and the forgery value (Section 3);
- `guard`: the `Host` allowlist, the forgery checks, the reply headers and the one handler of
  an unhandled exception, as one ASGI middleware (Sections 3 and 6);
- `store`: what the application keeps (`Store`), and `MemoryStore` for the unit tests;
- `postgres`: the store on Postgres, with the five tables and the deletion's transaction
  (Sections 3 and 5);
- `orders`: the checks of an order's fields and its prices (ADR 0013, Section 5);
- `runs`: the lookup that decides, on evidence, whether a run has ended (Section 2);
- `web`: the application object and its routes (`create_app`);
- `server`: the process, `python -m eoa.app`.

No module imports psycopg when it loads (`tests/unit/test_eoa_no_libpq.py`): `postgres` imports
it when it opens a connection.
"""

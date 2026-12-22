"""The checker: per-run verdicts, the aggregation per cell and its Wilson intervals (plan 4.2).

Pure logic, tested natively (plan Section 4.1, rule 3): no module of this package imports
psycopg, so it loads on a host without libpq. ADR 0008 records its definitions.
"""

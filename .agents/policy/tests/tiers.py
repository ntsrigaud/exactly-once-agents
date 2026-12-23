"""Test tiers (#1617): the slow tier, which runs only when the environment sets TEST_TIER=slow.

The slow tier holds the meta-tests that re-run other suites in subprocesses or measure how a
cost scales. They rarely change outcome on a change that leaves the code they run alone, so a
plain run skips them, and CI runs them nightly, on a push to `dev` or `main`, and when a change
touches a path of the step's `SLOW_TIER_PATHS`: `.agents/policy/`, the workflows, the test
runner, and each script a slow test runs end to end (`.github/workflows/ci.yml`,
`template-ci.yml`, `template-nightly.yml`). A new slow test goes into `SLOW_COVERS` of
`test_tiers.py`, with the paths it covers.

    from tiers import slow

    @slow
    class ScalingTest(unittest.TestCase):
        ...

A skipped test is reported as skipped, with the reason below, never as passed. The tier is read
when the decorator is applied, at import, as `unittest.skipUnless` reads its condition.
"""
import os
import unittest

VARIABLE = "TEST_TIER"
SLOW = "slow"
REASON = f"slow tier: set {VARIABLE}={SLOW}"


def slow_tier():
    """Whether this run includes the slow tier: TEST_TIER is exactly `slow`."""
    return os.environ.get(VARIABLE) == SLOW


def slow(test_item):
    """Skip a test class or method with REASON unless the run includes the slow tier."""
    if slow_tier():
        return test_item
    return unittest.skip(REASON)(test_item)

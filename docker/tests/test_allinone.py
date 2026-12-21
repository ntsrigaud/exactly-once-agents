"""Checks of docker/allinone.sh: the all-in-one launcher of ticket 1.1 (ADR 0009).

The launcher itself runs in the built image (`make image-check`, the GB10 job of
`.github/workflows/eoa-ci.yml`); these checks pin what its roles are given.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLINONE = ROOT / "docker" / "allinone.sh"


class AllInOne(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = ALLINONE.read_text(encoding="utf-8")

    def test_the_integration_dsn_names_the_launcher_postgres(self):
        # tests/integration/test_langgraph_facts.py skips without EOA_PG_DSN.
        self.assertRegex(
            self.text,
            re.compile(r'^export EOA_PG_DSN="\$\{EOA_PG_DSN:-'
                       r'postgresql://postgres@127\.0\.0\.1:\$\{port\}/postgres\}"$', re.M),
        )

    def test_the_dsn_is_exported_after_postgres_started(self):
        self.assertLess(self.text.index("trap stop_postgres EXIT"),
                        self.text.index("export EOA_PG_DSN="))


if __name__ == "__main__":
    unittest.main()

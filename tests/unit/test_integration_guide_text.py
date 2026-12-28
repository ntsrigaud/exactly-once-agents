"""The guide's code is the example's code (ticket 6.4, #209, AC2).

`docs/integrating-the-fix.md` shows Python in fenced blocks. Each block must stand in
`tests/integration/example_agent.py` as it is, line after line, and the blocks together must
show every function of the example, so the guide cannot drift from the code that
`tests/integration/test_integration_guide.py` runs.

The image holds the ADRs and no other document, so these tests skip there; the native tier runs
them on a checkout. They import nothing of `eoa`, and only read the example.
"""

from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "integrating-the-fix.md"
EXAMPLE = ROOT / "tests" / "integration" / "example_agent.py"
# A document beside the guide: where it is missing too, this is the image and no checkout.
BESIDE = ROOT / "docs" / "testing.md"
BLOCK = re.compile(r"^```python\n(.*?)^```$", re.M | re.S)
# The packages whose versions the guide names, each with the version of uv.lock.
MEASURED = (
    "langgraph",
    "langgraph-checkpoint",
    "langgraph-checkpoint-postgres",
    "langchain-core",
    "httpx",
    "psycopg",
)


@unittest.skipUnless(GUIDE.exists() or BESIDE.exists(), "the image holds no document but the ADRs")
class TheGuide(unittest.TestCase):
    def setUp(self) -> None:
        self.text = GUIDE.read_text(encoding="utf-8")
        self.blocks = BLOCK.findall(self.text)

    def test_ac2_each_code_block_is_the_example_s_own_lines(self) -> None:
        # Every fence that opens is a Python block this test read, or a plain one it knows.
        self.assertEqual(len(self.blocks), len(re.findall(r"^```\w+$", self.text, re.M)))
        self.assertGreaterEqual(len(self.blocks), 4)
        code = "\n" + EXAMPLE.read_text(encoding="utf-8")
        for block in self.blocks:
            with self.subTest(block.splitlines()[0]):
                self.assertIn("\n" + block, code)

    def test_ac2_the_blocks_show_every_function_of_the_example(self) -> None:
        code = EXAMPLE.read_text(encoding="utf-8")
        names = re.findall(r"^def (\w+)\(", code, re.M)
        self.assertGreaterEqual(len(names), 5)
        shown = "\n" + "\n".join(self.blocks)
        for name in names:
            with self.subTest(name):
                self.assertIn(f"\ndef {name}(", shown)

    def test_ac4_the_versions_it_names_are_those_of_the_lock_file(self) -> None:
        lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
        locked = {package["name"]: package["version"] for package in lock["package"]}
        for name in MEASURED:
            with self.subTest(name):
                self.assertIn(f"`{name}` {locked[name]}", self.text)

    def test_every_link_leads_to_a_file(self) -> None:
        links = re.findall(r"\]\((\.[^)#]+)", self.text)
        self.assertTrue(links)
        for link in links:
            with self.subTest(link):
                self.assertTrue((GUIDE.parent / link).exists(), f"{link} does not exist")


if __name__ == "__main__":
    unittest.main()

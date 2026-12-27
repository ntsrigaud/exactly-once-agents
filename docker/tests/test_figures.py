"""The figures and tables drawn from the frozen results (ticket 6.1, #18, AC2 and AC5).

Every file `experiments/figures/` draws, and `RESULTS.md`, is made again here from the frozen
files and must be the committed one, byte for byte. Then the figures themselves are read: their
numbers against the frozen files, their form (plain SVG 1.1, which `rsvg-convert` turns into
PDF), their marks without colour, and their geometry, since no test renders them: the width of
each text is estimated from the advances of DejaVu Sans, a wide face among those `sans-serif`
stands for, so a text that fits here fits in Helvetica or Liberation Sans too.

Standard library only, as the scripts are.
"""

import copy
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIGURES = ROOT / "experiments" / "figures"
sys.path[:0] = [str(FIGURES), str(ROOT / "src")]

import differences  # noqa: E402
import frozen  # noqa: E402
import heatmap  # noqa: E402
import latency  # noqa: E402
import results_page  # noqa: E402

from eoa.checker.stats import wilson  # noqa: E402
from eoa.services.contract import DURABILITIES, FAULTS, FIXES  # noqa: E402

CLASSES = ("arm64", "amd64")
HEATMAPS = {f"heatmap_{name}.py": FIGURES / f"heatmap-{name}.svg" for name in DURABILITIES}
LATENCIES = {f"latency_{name}.py": FIGURES / f"latency-{name}.svg" for name in CLASSES}
SCRIPTS = {
    **HEATMAPS,
    **LATENCIES,
    "differences.py": FIGURES / "differences.md",
    "results_page.py": ROOT / "RESULTS.md",
}
SVG = "{http://www.w3.org/2000/svg}"
# The width of a text column on A4 with margins of 25 mm, in points.
COLUMN_PT = 160 / 25.4 * 72
# Advances of DejaVu Sans in em; a character not named here is no wider than the last two.
ADVANCES = {
    **dict.fromkeys("0123456789", 0.636),
    **dict.fromkeys("., ", 0.318),
    **dict.fromkeys("[]()", 0.39),
    **dict.fromkeys("/:;|-", 0.361),
    **dict.fromkeys("ijl", 0.278),
    **dict.fromkeys("ftr", 0.411),
    **dict.fromkeys("mwMW%+", 0.99),
}
LOWER, OTHER = 0.635, 0.838


def advance(text, size):
    return size * sum(ADVANCES.get(c, LOWER if c.islower() else OTHER) for c in text)


def box(text):
    """`(left, top, right, bottom)` of a text element, by the estimate above."""
    size, x, y = (float(text.get(name)) for name in ("font-size", "x", "y"))
    width = advance(text.text, size) * (1.06 if text.get("font-weight") == "bold" else 1)
    left = x - {"start": 0, "middle": width / 2, "end": width}[text.get("text-anchor", "start")]
    return left, y - 0.76 * size, left + width, y + 0.24 * size


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def tree(svg):
    return ET.fromstring(svg.encode("utf-8"))


def texts(element):
    return [each.text for each in element.iter(f"{SVG}text")]


def groups(root, prefix):
    found = {each.get("id", ""): each for each in root.iter(f"{SVG}g")}
    return {name: each for name, each in found.items() if name.startswith(prefix)}


def luminance(colour):
    red, green, blue = (int(colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def differing():
    """The frozen results with one run of one cell changed on amd64: 29 duplicates, not 30."""
    data = copy.deepcopy(frozen.load())
    for cell in data.cells["amd64"]:
        if (cell["durability"], cell["fix"], cell["fault"]) == ("sync", "none", "T4"):
            cell.update(duplicate_runs="29", duplicates="29")
    return data


class DrawnAgainTest(unittest.TestCase):
    """AC5: each script gives the committed file again, and each figure has its own script."""

    def test_every_script_draws_the_committed_file_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as directory:
            for script, committed in SCRIPTS.items():
                with self.subTest(script):
                    out = Path(directory) / committed.name
                    command = [sys.executable, "-I", str(FIGURES / script), str(out)]
                    done = subprocess.run(command, capture_output=True, text=True, check=False)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(out.read_bytes(), committed.read_bytes())

    def test_every_committed_figure_has_a_script(self):
        drawn = {path for path in SCRIPTS.values() if path.parent == FIGURES}
        found = {path for path in FIGURES.iterdir() if path.suffix in (".svg", ".md")}
        self.assertEqual(found, drawn)

    def test_the_numbers_follow_the_frozen_files(self):
        # Other results give other figures: a number typed into a script would stay.
        data = copy.deepcopy(frozen.load())
        for name in CLASSES:
            for cell in data.cells[name]:
                cell.update(runs="17", duplicate_runs="5", duplicates="5")
            for row in data.bench[name]:
                row.update(count="777", p50_ms="3.250000", p99_ms="4.500000")
        for durability in DURABILITIES:
            drawn = heatmap.draw(data, durability)
            self.assertIn("5 of 17", drawn)
            self.assertNotRegex(drawn, r"\b30\b")
        for name in CLASSES:
            drawn = latency.draw(data, name)
            self.assertIn("3.250", drawn)
            self.assertIn("777 calls", drawn)
            self.assertNotIn("1000", drawn)
        page = results_page.draw(data)
        self.assertNotIn("30 runs", page)
        for old in ("6.100", "25.726", "0.1135"):
            self.assertNotIn(old, page)


class PlainSvgTest(unittest.TestCase):
    """The form the report needs, and what a reader sees in print."""

    def setUp(self):
        data = differing()
        self.figures = {
            path.name: path.read_text(encoding="utf-8")
            for path in (*HEATMAPS.values(), *LATENCIES.values())
        }
        # Two panels are drawn only when the classes differ: no committed figure shows them.
        self.figures["two panels"] = heatmap.draw(data, "sync")

    def test_only_plain_elements_and_a_generic_font(self):
        allowed = {"svg", "title", "desc", "g", "rect", "line", "path", "circle", "text"}
        for name, svg in self.figures.items():
            with self.subTest(name):
                root = tree(svg)
                self.assertEqual(root.get("version"), "1.1")
                self.assertLessEqual({each.tag.removeprefix(SVG) for each in root.iter()}, allowed)
                self.assertNotRegex(svg, r"\b(?:style|class|href)=|url\(|<!ENTITY|<!DOCTYPE")
                fonts = {each.get("font-family") for each in root.iter()} - {None}
                self.assertEqual(fonts, {"sans-serif"})
                self.assertNotRegex(svg, r"\d\.\d{4,}|e-\d|nan|inf\b(?!o)")

    def test_text_is_at_least_8_pt_at_the_width_of_the_column(self):
        for name, svg in self.figures.items():
            root = tree(svg)
            width = float(root.get("viewBox").split()[2])
            for text in root.iter(f"{SVG}text"):
                with self.subTest(name, text=text.text):
                    self.assertGreaterEqual(float(text.get("font-size")) * COLUMN_PT / width, 8)

    def test_no_text_leaves_the_figure_or_meets_another(self):
        for name, svg in self.figures.items():
            root = tree(svg)
            _, _, width, height = map(float, root.get("viewBox").split())
            boxes = [(text.text, box(text)) for text in root.iter(f"{SVG}text")]
            for text, (left, top, right, bottom) in boxes:
                with self.subTest(name, text=text):
                    self.assertGreaterEqual(min(left, top), 0)
                    self.assertLessEqual(right, width)
                    self.assertLessEqual(bottom, height)
            for (one, a), (other, b) in combinations(boxes, 2):
                self.assertFalse(overlap(a, b), f"{name}: {one!r} meets {other!r}")

    def test_the_text_of_a_heatmap_s_cell_stays_in_it(self):
        for name, svg in self.figures.items():
            for cell, group in groups(tree(svg), "cell-").items():
                rect = group.find(f"{SVG}rect")
                x, y, w, h = (float(rect.get(key)) for key in ("x", "y", "width", "height"))
                for text in group.iter(f"{SVG}text"):
                    left, top, right, bottom = box(text)
                    with self.subTest(name, cell=cell, text=text.text):
                        self.assertTrue(x < left and right < x + w and y < top and bottom < y + h)


class HeatmapTest(unittest.TestCase):
    """AC2: fix by fault, the duplicate rate with its interval, for both architectures."""

    def expected(self, count, runs):
        low, high = wilson(count, runs)
        return [f"{count / runs:.2f}", f"[{low:.3f}, {high:.3f}]", f"{count} of {runs}"]

    def test_every_cell_shows_its_rate_interval_and_runs_on_both_classes(self):
        data = frozen.load()
        for durability, path in zip(DURABILITIES, HEATMAPS.values(), strict=True):
            root = tree(path.read_text(encoding="utf-8"))
            cells = groups(root, "cell-")
            self.assertEqual(len(cells), len(FIXES) * len(FAULTS))
            for name in CLASSES:
                for row in data.cells[name]:
                    if row["durability"] != durability:
                        continue
                    with self.subTest(durability, fix=row["fix"], fault=row["fault"]):
                        shown = texts(cells[f"cell-both-{row['fix']}-{row['fault']}"])
                        count, runs = int(row["duplicate_runs"]), int(row["runs"])
                        self.assertEqual(shown, self.expected(count, runs))

    def test_the_figure_says_that_the_classes_agree_and_the_runs_of_a_cell(self):
        for durability, path in zip(DURABILITIES, HEATMAPS.values(), strict=True):
            words = " ".join(texts(tree(path.read_text(encoding="utf-8"))))
            self.assertIn(f"durability {durability}", words)
            self.assertIn("30 runs per cell on each class", words)
            self.assertIn("arm64 (aarch64) and amd64 (x86_64) agree on every count", words)

    def test_classes_that_differ_are_drawn_apart_with_the_cell_marked(self):
        root = tree(heatmap.draw(differing(), "sync"))
        self.assertEqual(len(groups(root, "cell-")), 2 * len(FIXES) * len(FAULTS))
        cells = groups(root, "cell-")
        self.assertEqual(texts(cells["cell-arm64-none-T4"]), self.expected(30, 30))
        self.assertEqual(texts(cells["cell-amd64-none-T4"]), self.expected(29, 30))
        words = " ".join(texts(root))
        self.assertNotIn("agree on every count", words)
        self.assertIn("1 cell differs", words)
        # The same data leave the two other durabilities as they are.
        self.assertEqual(len(groups(tree(heatmap.draw(differing(), "exit")), "cell-")), 24)

    def test_the_figure_of_exit_alone_says_that_nothing_is_saved_during_a_run(self):
        # Its columns T5 and T6 are "crash after the writes" and "after checkpoint" (#217).
        for durability, path in zip(DURABILITIES, HEATMAPS.values(), strict=True):
            words = " ".join(texts(tree(path.read_text(encoding="utf-8"))))
            said = "Under exit nothing is saved during a run" in words
            self.assertEqual(said, durability == "exit", durability)

    def test_the_shade_follows_the_rate_without_colour(self):
        shades = [luminance(heatmap.shade(step / 10)) for step in range(11)]
        self.assertEqual(shades, sorted(shades, reverse=True))
        self.assertGreater(shades[0] - shades[-1], 150)
        for step in range(11):
            contrast = abs(luminance(heatmap.ink(step / 10)) - shades[step])
            self.assertGreater(contrast, 95)


class LatencyTest(unittest.TestCase):
    """AC2: the benchmark, one chart per class."""

    def test_the_chart_shows_both_percentiles_and_the_difference_of_the_medians(self):
        data = frozen.load()
        for name, path in zip(CLASSES, LATENCIES.values(), strict=True):
            rows = groups(tree(path.read_text(encoding="utf-8")), "fix-")
            self.assertEqual(list(rows), [f"fix-{fix}" for fix in FIXES])
            none = Decimal(data.bench[name][0]["p50_ms"])
            for row in data.bench[name]:
                with self.subTest(name, fix=row["fix"]):
                    p50, p99 = Decimal(row["p50_ms"]), Decimal(row["p99_ms"])
                    more = "0" if row["fix"] == "none" else f"{p50 - none:+.3f}"
                    shown = texts(rows[f"fix-{row['fix']}"])
                    self.assertEqual(shown, [row["fix"], f"{p50:.3f}", f"{p99:.3f}", more])

    def test_the_two_marks_differ_in_shape_and_lie_on_the_axis(self):
        data = frozen.load()
        for name, path in zip(CLASSES, LATENCIES.values(), strict=True):
            rows = groups(tree(path.read_text(encoding="utf-8")), "fix-")
            points = []
            for row in data.bench[name]:
                group = rows[f"fix-{row['fix']}"]
                circle, diamond = group.findall(f"{SVG}circle"), group.findall(f"{SVG}path")
                self.assertEqual((len(circle), len(diamond)), (1, 1))
                self.assertNotEqual(circle[0].get("fill"), diamond[0].get("fill"))
                points.append((float(row["p50_ms"]), float(circle[0].get("cx"))))
                top = re.match(r"M([\d.]+) ", diamond[0].get("d"))
                points.append((float(row["p99_ms"]), float(top.group(1))))
            # One linear scale: every point is where the first and the last put it.
            points.sort()
            (low, start), (high, end) = points[0], points[-1]
            for value, x in points:
                self.assertAlmostEqual(x, start + (value - low) * (end - start) / (high - low), 1)

    def test_the_axis_reaches_every_mark_and_no_mark_meets_a_number(self):
        for path in LATENCIES.values():
            root = tree(path.read_text(encoding="utf-8"))
            ticks = {
                float(text.get("x")): float(text.text)
                for text in root.findall(f"{SVG}text")
                if re.fullmatch(r"[\d.]+", text.text)
            }
            end = max(ticks)
            self.assertEqual(min(ticks.values()), 0)
            for name, group in groups(root, "fix-").items():
                circle, line = group.find(f"{SVG}circle"), group.find(f"{SVG}line")
                with self.subTest(path.name, fix=name):
                    self.assertLessEqual(float(line.get("x2")), end)
                    radius, x, y = (float(circle.get(key)) for key in ("r", "cx", "cy"))
                    self.assertGreaterEqual(x, min(ticks))
                    marks = (x - radius, y - 5, float(line.get("x2")) + 5, y + 5)
                    for text in group.iter(f"{SVG}text"):
                        self.assertFalse(overlap(marks, box(text)), text.text)

    def test_the_chart_says_how_many_calls_and_claims_no_comparison(self):
        for path in LATENCIES.values():
            words = " ".join(texts(tree(path.read_text(encoding="utf-8"))))
            self.assertIn("1000 calls per fix value (5 repetitions of 200)", words)
            self.assertIn("difference of two medians", words)


class ResultsPageTest(unittest.TestCase):
    """What the page says of the CI runs and the machines (#217, from the review of #215)."""

    def test_whether_a_shard_was_run_again_follows_the_recorded_attempts(self):
        data = copy.deepcopy(frozen.load())
        self.assertIn("None was run again.", results_page.draw(data))
        data.sources["matrix"]["attempts"]["amd64"] = 2
        page = results_page.draw(data)
        self.assertNotIn("None was run again", page)
        self.assertIn("The run of amd64 was attempted 2 times.", page)

    def test_the_page_says_that_the_amd64_class_is_two_machines(self):
        page = (ROOT / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn("The amd64 class is two machines", page)


class DifferencesTest(unittest.TestCase):
    """AC2: the table of every cell whose results differ, with the reason."""

    def test_the_committed_table_says_that_no_count_differs(self):
        table = (FIGURES / "differences.md").read_text(encoding="utf-8")
        self.assertIn("No cell differs", table)
        for column in frozen.COUNT_COLUMNS:
            self.assertIn(f"| `{column}` | 72 | 0 |", table)

    def test_the_compared_columns_are_those_of_the_checker(self):
        # compare.py cannot be imported here: it needs httpx, through the workload.
        source = (ROOT / "src" / "eoa" / "checker" / "compare.py").read_text(encoding="utf-8")
        listed = re.search(r"^COUNT_COLUMNS = \((.*?)^\)", source, re.M | re.S).group(1)
        self.assertEqual(frozen.COUNT_COLUMNS, tuple(re.findall(r'"(\w+)"', listed)))

    def test_a_cell_that_differs_is_listed_with_its_reason_and_never_without_one(self):
        with self.assertRaisesRegex(ValueError, "sync/none/T4"):
            differences.draw(differing())
        table = differences.draw(differing(), {"sync/none/T4": "a stalled run"})
        self.assertIn("| `sync/none/T4` | `duplicate_runs` | 30 | 29 | a stalled run |", table)
        self.assertNotIn("No cell differs", table)


if __name__ == "__main__":
    unittest.main()

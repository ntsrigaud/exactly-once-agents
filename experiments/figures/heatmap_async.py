"""Draw `heatmap-async.svg`: fix by fault under durability `async` (heatmap.py)."""

import sys
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import frozen
import heatmap

if __name__ == "__main__":
    frozen.run(partial(heatmap.draw, durability="async"), frozen.FIGURES / "heatmap-async.svg")

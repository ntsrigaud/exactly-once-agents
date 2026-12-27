"""Draw `heatmap-sync.svg`: fix by fault under durability `sync` (heatmap.py)."""

import sys
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import frozen
import heatmap

if __name__ == "__main__":
    frozen.run(partial(heatmap.draw, durability="sync"), frozen.FIGURES / "heatmap-sync.svg")

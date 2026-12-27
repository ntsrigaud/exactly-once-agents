"""Draw `latency-arm64.svg`: the benchmark on class `arm64` (latency.py)."""

import sys
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import frozen
import latency

if __name__ == "__main__":
    frozen.run(partial(latency.draw, name="arm64"), frozen.FIGURES / "latency-arm64.svg")

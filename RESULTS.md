# Results

This page is written by `experiments/figures/results_page.py` from the frozen files of `experiments/results/`; do not edit it. It says what was measured, where each number comes from and what was not measured. The terms (cell, fault, fix, duplicate, belief mismatch) are those of [ADR 0005](./docs/adr/0005-frozen-harness-interfaces.md), [ADR 0007](./docs/adr/0007-fix-protocol-intent-log-and-server-dedup.md) and [ADR 0008](./docs/adr/0008-statistics-wilson-intervals-and-verdict-definitions.md).

## Where the Numbers Come From

| Results | Class | CI run | Commit | Image id |
|---|---|---|---|---|
| Matrix `full` | `arm64` | 51881692998 | `f36312e466a1c6565488e852ab1cc1e163025744` | `sha256:0e66ea1ec7eaba4c8b09f31d181fcb11f5c9a406471a43d371f9fa95517376d2` |
| Matrix `full` | `amd64` | 51883138572 | `f36312e466a1c6565488e852ab1cc1e163025744` | `sha256:16dbf85b1a50eb923d61b5e157b3e5dd7bb450b00e32e58e49b038f29db13cae` |
| Benchmark | `arm64` | 51909117895 | `8150dd90cf923454b591fa2b0e97df622aecefc5` | `sha256:08c5eb72a198c2708f66dc60fab8d5cf4649499fcd960f06a04f99de3300cc00` |
| Benchmark | `amd64` | 51909117895 | `8150dd90cf923454b591fa2b0e97df622aecefc5` | `sha256:8805cf42d0a97557ddc2a0e9df31b15b882c51f2f77cb3530b2e6b258cc3c1b3` |

- **The classes** are the runner classes of [ADR 0004](./docs/adr/0004-self-hosted-runner-classes.md): arm64 (aarch64) and amd64 (x86_64). The amd64 class is two machines, laptops with different processors that take the jobs of one class; the arm64 class is one. Every run was made in CI, in the image built from the commit, under the launcher `allinone-buildah-run`.
- **The image id** is the identifier of the image's configuration on the machine that built it. It is not a registry digest: the image was pushed to no registry. The base image has one, `docker.io/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`.
- **The shards**: on arm64, 0 of the 10 shards failed (attempt 1 of the run) and on amd64, 0 of the 10 shards failed (attempt 1 of the run). None was run again.
- **The frozen files** hold one row for each of the 4320 runs (`matrix-runs-*.csv`), the aggregates the matrix workflow published (`matrix-cells-*.csv`), the containers and the versions of the runs, and the benchmark's four files per class. `docker/tests/test_results.py` computes every column of both aggregates from the rows, and compares each file with `experiments/results/SHA256SUMS`; `docker/tests/test_figures.py` draws the figures and this page again and compares the bytes. Both run in `make docker-test`, with no access to CI.

## The Matrix

- Class arm64: 2160 runs in 72 cells, 0 ended `run_failed`, 0 miss an effect, 240 hold a duplicate (240 duplicates in all), 240 end with a belief the ledgers contradict.
- Class amd64: 2160 runs in 72 cells, 0 ended `run_failed`, 0 miss an effect, 240 hold a duplicate (240 duplicates in all), 240 end with a belief the ledgers contradict.

| Fix | Cells | Runs, arm64 | Runs with a duplicate, arm64 | Runs, amd64 | Runs with a duplicate, amd64 |
|---|---|---|---|---|---|
| `none` | 18 | 540 | 240 | 540 | 240 |
| `client` | 18 | 540 | 0 | 540 | 0 |
| `server` | 18 | 540 | 0 | 540 | 0 |
| `both` | 18 | 540 | 0 | 540 | 0 |

The cells with a duplicate:

- Class arm64, durability `exit`, fix `none`: 30 of 30 runs at T3, T4, T5, T6.
- Class arm64, durability `async`, fix `none`: 30 of 30 runs at T3, T4.
- Class arm64, durability `sync`, fix `none`: 30 of 30 runs at T3, T4.
- Class amd64, durability `exit`, fix `none`: 30 of 30 runs at T3, T4, T5, T6.
- Class amd64, durability `async`, fix `none`: 30 of 30 runs at T3, T4.
- Class amd64, durability `sync`, fix `none`: 30 of 30 runs at T3, T4.

A cell where 0 of 30 runs hold a duplicate has the Wilson 95% interval [0.0000, 0.1135]: the runs do not exclude a rate up to its upper bound.

![Runs with a duplicate, durability exit](./experiments/figures/heatmap-exit.svg)

![Runs with a duplicate, durability async](./experiments/figures/heatmap-async.svg)

![Runs with a duplicate, durability sync](./experiments/figures/heatmap-sync.svg)

## Where the Two Architectures Differ

No cell differs: the 72 cells have the same counts on arm64 and amd64, so the table of the differing cells has no row. What was compared:

| Count | Cells compared | Cells that differ |
|---|---|---|
| `runs` | 72 | 0 |
| `failed_runs` | 72 | 0 |
| `duplicate_runs` | 72 | 0 |
| `missing_runs` | 72 | 0 |
| `belief_mismatch_runs` | 72 | 0 |
| `duplicates` | 72 | 0 |

The restarts of a run, which the checker does not compare, are also the same run by run in 72 of 72 cells. The times differ and are not compared (ADR 0008, Section 4):

| Over the 72 cells, in ms | arm64 | amd64 |
|---|---|---|
| Median time of a cell's runs | 816.501 to 1642.537 | 1920.093 to 3797.244 |
| Median recovery of a cell's runs, cells with a crash | 773.028 to 923.253 | 1880.391 to 2027.786 |

## The Benchmark

The time of one `payments.charge` call under each fix value, with no fault, at durability `sync`: 5 repetitions of 200 calls. A percentile is the nearest rank, a time that was measured. The last column is a difference of two medians, each over all calls of its fix value, taken before rounding; it is not a median of paired differences, and nothing beyond it is claimed ([docs/testing.md](./docs/testing.md), The Benchmark).

| Class | Fix | Calls | p50, ms | p99, ms | p50 minus `none`, ms |
|---|---|---|---|---|---|
| `arm64` | `none` | 1000 | 6.100 | 8.148 | 0 |
| `arm64` | `client` | 1000 | 9.545 | 19.948 | +3.446 |
| `arm64` | `server` | 1000 | 7.258 | 15.657 | +1.159 |
| `arm64` | `both` | 1000 | 11.126 | 17.742 | +5.026 |
| `amd64` | `none` | 1000 | 25.726 | 191.653 | 0 |
| `amd64` | `client` | 1000 | 43.211 | 364.455 | +17.485 |
| `amd64` | `server` | 1000 | 33.390 | 107.558 | +7.665 |
| `amd64` | `both` | 1000 | 54.175 | 275.027 | +28.450 |

![Time of one call, class arm64](./experiments/figures/latency-arm64.svg)

![Time of one call, class amd64](./experiments/figures/latency-amd64.svg)

## What Was Not Measured

- **Other workloads and a live model.** Every run is workload W1 with the scripted model (ADR 0006). The live model of the application was never called in a run of the matrix or of the benchmark.
- **Other faults.** A run has at most one fault, one of `T2`, `T3`, `T4`, `T5`, `T6`, at its first occurrence. A second crash in one run is no cell of the matrix.
- **A request still in flight.** No fault of the matrix leaves one, so the cells cannot show the difference between the fixes `client` and `both` that ADR 0007 (Section 7) states: `client` alone can then write a second effect. An integration test shows it, not these runs.
- **A rate below the interval's bound.** 30 runs per cell cannot tell a rate of 0 from a small one (above).
- **The fix's cost elsewhere.** The benchmark times `payments.charge` alone: not the email service, not a call after a fault, not the checkpoints, and no durability but `sync`.
- **The architectures' speed.** The classes are different machines, shared with other jobs (ADR 0004). Their times are given side by side and are not compared; no time was tested for significance.
- **The Compose launcher.** No run of the matrix or of the benchmark on this page was made under it.

## Every Cell

Matrix `full`, in the matrix's order. The commit and the image id are cut to 12 digits; they are whole in the first table. A cell's runs are spread over the shards of its class, one container each: the containers are in the next section.

### Class arm64 (aarch64)

| Cell | Runs | Failed | Runs with a duplicate | Wilson 95% interval of their rate | Runs with a missing effect | Runs with a belief mismatch | Median time of a run, ms | Commit | Image id | Host |
|---|---|---|---|---|---|---|---|---|---|---|
| `exit/none/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 817.092 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/none/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1487.671 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/none/T3` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 891.755 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/none/T4` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 1486.187 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/none/T5` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 1462.199 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/none/T6` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 1538.231 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/client/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 865.981 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/client/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1538.014 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/client/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 966.108 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/client/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1588.492 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/client/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1613.994 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/client/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1588.193 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/server/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 892.594 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/server/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1620.084 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/server/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 968.857 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/server/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1639.121 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/server/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1639.452 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/server/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1639.053 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/both/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 866.386 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/both/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1613.850 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/both/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 966.508 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/both/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1588.343 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/both/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1589.309 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `exit/both/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1588.876 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/none/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 866.143 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/none/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1486.756 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/none/T3` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 916.651 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/none/T4` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 1488.501 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/none/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1536.985 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/none/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1536.843 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/client/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 816.677 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/client/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1537.251 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/client/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 916.811 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/client/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1538.194 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/client/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1538.643 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/client/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1512.966 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/server/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 816.501 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/server/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1513.952 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/server/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 916.237 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/server/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1538.116 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/server/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1614.244 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/server/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1642.537 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/both/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 916.179 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/both/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1513.792 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/both/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 916.334 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/both/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1537.259 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/both/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1539.271 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `async/both/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1538.169 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/none/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 866.308 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/none/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1488.800 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/none/T3` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 967.378 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/none/T4` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 1640.770 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/none/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1513.684 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/none/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1537.496 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/client/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 916.208 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/client/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1537.662 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/client/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 916.731 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/client/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1487.711 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/client/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1489.464 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/client/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1536.780 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/server/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 816.827 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/server/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1487.244 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/server/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 891.720 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/server/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1512.771 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/server/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1537.617 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/server/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1537.151 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/both/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 866.327 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/both/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1537.605 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/both/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1016.131 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/both/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1587.191 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/both/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1587.947 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |
| `sync/both/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1562.359 | `f36312e466a1` | `0e66ea1ec7ea` | 10 containers |

### Class amd64 (x86_64)

| Cell | Runs | Failed | Runs with a duplicate | Wilson 95% interval of their rate | Runs with a missing effect | Runs with a belief mismatch | Median time of a run, ms | Commit | Image id | Host |
|---|---|---|---|---|---|---|---|---|---|---|
| `exit/none/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1920.093 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/none/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3618.236 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/none/T3` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 2019.956 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/none/T4` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 3626.405 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/none/T5` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 3653.698 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/none/T6` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 3620.016 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/client/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1970.762 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/client/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3669.197 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/client/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2070.770 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/client/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3695.232 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/client/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3605.122 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/client/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3695.479 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/server/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1969.797 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/server/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3623.405 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/server/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2020.279 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/server/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3522.874 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/server/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3523.244 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/server/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3744.695 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/both/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1969.441 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/both/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3693.026 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/both/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2071.383 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/both/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3748.094 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/both/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3721.293 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `exit/both/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3647.077 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/none/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2020.476 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/none/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3724.678 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/none/T3` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 2071.060 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/none/T4` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 3746.405 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/none/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3795.962 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/none/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3696.996 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/client/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2020.354 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/client/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3757.242 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/client/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2070.707 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/client/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3797.244 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/client/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3796.786 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/client/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3796.088 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/server/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2020.095 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/server/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3697.235 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/server/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2070.237 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/server/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3745.892 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/server/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3779.945 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/server/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3625.698 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/both/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2019.324 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/both/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3771.777 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/both/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2070.149 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/both/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3772.041 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/both/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3795.879 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `async/both/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3795.677 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/none/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1970.081 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/none/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3696.492 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/none/T3` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 2070.358 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/none/T4` | 30 | 0 | 30 | [0.8865, 1.0000] | 0 | 30 | 3695.030 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/none/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3696.046 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/none/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3650.855 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/client/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2019.870 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/client/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3632.717 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/client/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2069.950 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/client/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3576.820 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/client/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3721.672 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/client/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3605.580 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/server/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 1970.140 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/server/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3602.561 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/server/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2069.992 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/server/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3745.453 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/server/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3670.884 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/server/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3696.243 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/both/none` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2020.222 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/both/T2` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3746.267 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/both/T3` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 2119.676 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/both/T4` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3747.825 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/both/T5` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3795.749 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |
| `sync/both/T6` | 30 | 0 | 0 | [0.0000, 0.1135] | 0 | 0 | 3748.691 | `f36312e466a1` | `16dbf85b1a50` | 10 containers |

## The Hosts

A run records its host as the container's name, not the machine's, which this page does not give. The kernel is the machine's.

| Class | Shard | Host | Architecture | Kernel | Runs |
|---|---|---|---|---|---|
| arm64 | 1/10 | `0e930ecb0e02` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 2/10 | `0c2af4bde588` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 3/10 | `3bcb85958253` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 4/10 | `0a191a8b7ac0` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 5/10 | `a82bf0a5d25c` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 6/10 | `1cc080f72c3c` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 7/10 | `052cba5d8ba9` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 8/10 | `f1b939f535b0` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 9/10 | `4aabd19d95fd` | aarch64 | 6.17.0-1029-nvidia | 216 |
| arm64 | 10/10 | `821ac4e46405` | aarch64 | 6.17.0-1029-nvidia | 216 |
| amd64 | 1/10 | `ddaa60c00a64` | x86_64 | 7.0.0-44-generic | 216 |
| amd64 | 2/10 | `8d37c74535ee` | x86_64 | 7.0.0-44-generic | 216 |
| amd64 | 3/10 | `db732eb35bb4` | x86_64 | 7.0.0-44-generic | 216 |
| amd64 | 4/10 | `9f9c78805fe6` | x86_64 | 7.0.0-44-generic | 216 |
| amd64 | 5/10 | `a4a97c12ae71` | x86_64 | 7.0.0-48-generic | 216 |
| amd64 | 6/10 | `aa3124b0657c` | x86_64 | 7.0.0-48-generic | 216 |
| amd64 | 7/10 | `a7b829b89f45` | x86_64 | 7.0.0-44-generic | 216 |
| amd64 | 8/10 | `c308527a2809` | x86_64 | 7.0.0-48-generic | 216 |
| amd64 | 9/10 | `64ff0708b52a` | x86_64 | 7.0.0-48-generic | 216 |
| amd64 | 10/10 | `979be9078ca5` | x86_64 | 7.0.0-44-generic | 216 |
| arm64 | benchmark | `5f717f066e1e` | aarch64 | 6.17.0-1029-nvidia | none |
| amd64 | benchmark | `8b2e4fcc5eee` | x86_64 | 7.0.0-44-generic | none |

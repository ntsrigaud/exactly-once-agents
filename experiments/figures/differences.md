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

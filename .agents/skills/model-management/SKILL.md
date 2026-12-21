---
name: model-management
description: >-
  Use this skill to provision new ML models, manage VRAM allocations, or troubleshoot GPU
  memory issues. This skill is optional and only relevant for ML/AI projects that use local
  model inference. Activate only when the project includes ML model management.
---

## Prerequisites

This skill applies only when:
- The project performs local ML inference.
- `.agents/config.json → "vram_limit_gib"` is set to a non-null value.

For local LLM setup (agent models, not project models), see `llm-local-adapter` skill instead.

---

## Model Provisioning Procedure

When tasked with adding a new model to the project:

1. **Update Configuration**: Add the model's entry to the project's model configuration file (e.g., `config/models.json`). The exact format is project-specific; follow the existing schema in that file.

2. **Verify Volume Placement**: Ensure the model's destination path is correct for the project's storage architecture. Models must be placed in the directory structure defined by the project (e.g., under `models/`, `storage/models/`, etc.).

3. **Trigger Synchronization**: Run the project's model sync command if one exists. This is typically defined in the project's `Makefile` or equivalent build system.

4. **Validation**: Verify the model configuration file remains valid JSON/YAML after changes:
   ```bash
   python3 -m json.tool config/models.json > /dev/null
   ```

---

## Hardware & Resource Constraints

### VRAM Ceiling Enforcement

The project's VRAM limit is defined in `.agents/config.json → "vram_limit_gib"`.

Before recommending any model combination:
- Sum the VRAM requirements of all concurrently loaded models.
- Ensure the total does not exceed the configured `vram_limit_gib`.
- Any model combination that exceeds the VRAM ceiling is strictly prohibited to prevent Out-of-Memory crashes.

### Memory Management (Unified Memory Architectures)

On systems with Unified Memory Architecture (e.g., Apple M-series, NVIDIA DGX Spark):
- Memory is shared between CPU and GPU; fragmentation can occur.
- If OOM issues arise despite being within VRAM capacity, flush the buffer cache:
  ```bash
  sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'
  ```
  (Linux only — not applicable on macOS.)

### Common Model VRAM Requirements (Reference)

| Model Size | Approximate VRAM (fp16) | Approximate VRAM (int4) |
|---|---|---|
| 7B parameters | 14 GiB | 4 GiB |
| 13B parameters | 26 GiB | 7 GiB |
| 32B parameters | 64 GiB | 18 GiB |
| 70B parameters | 140 GiB | 40 GiB |

Quantized (int4/int8) models significantly reduce VRAM requirements at some quality cost.

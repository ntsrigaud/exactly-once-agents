# What the model service serves of a past request

- **Date**: 2026-12-26 12:45:31 UTC
- **Model**: qwen2.5-3b-instruct-q4_k_m
- **Architecture**: arm64
- **Server**: build `b13709-4d2408eae`
- **Marker**: `eoa4a85753e740da044`, sent once, as the address of a request

| Route (`GET`) | After the marker's request | After one more request |
|---|---|---|
| `/slots` | 501, 132 bytes, no marker | 501, 132 bytes, no marker |
| `/props` | 200, 4556 bytes, no marker | 200, 4556 bytes, no marker |
| `/metrics` | 501, 136 bytes, no marker | 501, 136 bytes, no marker |
| `/health` | 200, 15 bytes, no marker | 200, 15 bytes, no marker |
| `/v1/models` | 200, 784 bytes, no marker | 200, 784 bytes, no marker |
| `/` | 415, 44 bytes, no marker | 415, 44 bytes, no marker |

This table is an observation, not a verdict. It does not show the server's log or its memory. For the log, with the container's name in place of `<container>`, this prints the number of log lines that hold the marker:

```sh
docker logs <container> 2>&1 | grep -c eoa4a85753e740da044
```

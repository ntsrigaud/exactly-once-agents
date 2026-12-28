# eoa-llm: the application's model service (ADR 0012, Section 9; ADR 0009, amended 2026-12-26).
# llama.cpp's server, pinned by digest, with one file of model weights, pinned by SHA-256 and
# size, put in at build time. Nothing is downloaded at run time: the service runs on the
# stack's internal network alone and could not.
#
# Build it with `make llm-image`, on a machine with network access: the Makefile reads the
# pins from docker/llm/pins.env through docker/llm/pins.py and refuses to build while a pin
# the build needs is still a placeholder. The context is docker/llm/ alone. No CI job builds
# this image, and no result of the experiment comes from it.
#
# No `# syntax=` line and no heredoc, as in docker/Dockerfile. No `ADD --checksum` either: the
# weights are verified with `sha256sum --check` in a RUN step (ADR 0012, How the weights reach
# the image).

# The stage that downloads: the Python image docker/Dockerfile is built on, by the same
# multi-architecture index digest (docker/tests/test_llm_image.py holds the two equal).
ARG FETCH_IMAGE=docker.io/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# The server image, `<repository>@sha256:<digest>` for the architecture of the build. It has no
# default: docker/llm/pins.py gives it from pins.env.
ARG LLAMA_IMAGE

# weights: download the one file at the pinned snapshot, and fail unless its SHA-256 and its
# size are the pinned ones. fetch.py goes on after a connection that fails (#188); it judges
# nothing, and stays out of /weights, which the final stage copies.
FROM ${FETCH_IMAGE} AS weights
ARG MODEL_REPOSITORY
ARG MODEL_REVISION
ARG MODEL_FILE
ARG MODEL_SHA256
ARG MODEL_SIZE_BYTES
COPY fetch.py /fetch.py
WORKDIR /weights
RUN set -eu; \
    case "${MODEL_SHA256}" in \
      *[!0-9a-f]*|"") \
        echo "eoa-llm: MODEL_SHA256 is '${MODEL_SHA256}', not a SHA-256: build with make llm-image, which reads docker/llm/pins.env" >&2; \
        exit 1 ;; \
    esac; \
    python /fetch.py \
      "https://huggingface.co/${MODEL_REPOSITORY}/resolve/${MODEL_REVISION}/${MODEL_FILE}" \
      "${MODEL_FILE}"; \
    echo "${MODEL_SHA256}  ${MODEL_FILE}" | sha256sum --check --strict; \
    size="$(stat -c %s "${MODEL_FILE}")"; \
    if [ "${size}" != "${MODEL_SIZE_BYTES}" ]; then \
      echo "eoa-llm: ${MODEL_FILE} is ${size} bytes, not the pinned ${MODEL_SIZE_BYTES}" >&2; \
      exit 1; \
    fi

# llm: the pinned server with the verified file. This stage has no RUN step: it downloads
# nothing and changes nothing of the server image but the file, the labels, the user and the
# command. The entrypoint is the server image's own.
FROM ${LLAMA_IMAGE} AS llm
ARG LLAMA_IMAGE
ARG LLAMA_BUILD
ARG LLAMA_LICENSE
ARG MODEL_REPOSITORY
ARG MODEL_REVISION
ARG MODEL_FILE
ARG MODEL_SHA256
ARG MODEL_SIZE_BYTES
ARG MODEL_LICENSE
# root owns the file: the service reads it and cannot write it.
COPY --from=weights /weights/ /models/
LABEL org.opencontainers.image.title="eoa-llm" \
      org.opencontainers.image.licenses="${LLAMA_LICENSE} AND ${MODEL_LICENSE}" \
      eoa.llm.server.image="${LLAMA_IMAGE}" \
      eoa.llm.server.build="${LLAMA_BUILD}" \
      eoa.llm.server.licence="${LLAMA_LICENSE}" \
      eoa.llm.model.repository="${MODEL_REPOSITORY}" \
      eoa.llm.model.revision="${MODEL_REVISION}" \
      eoa.llm.model.file="${MODEL_FILE}" \
      eoa.llm.model.sha256="${MODEL_SHA256}" \
      eoa.llm.model.size-bytes="${MODEL_SIZE_BYTES}" \
      eoa.llm.model.licence="${MODEL_LICENSE}"
# UID 10001, as every service of the stack (ADR 0012, Section 1, Hardening). Whether the pinned
# server starts as that user on a read-only root is the maintainer's first check of the image.
USER 10001:10001
EXPOSE 8080
# `--jinja -c 4096 -t 4` and no GPU: as the spike ran it (ADR 0012, The pins). Every flag below
# exists in the pinned build: read in llama.cpp's `common/arg.cpp` at commit 4d2408eae (#168,
# comment of 2026-12-26). Two are there for ADR 0012, Section 5: `--no-slots`, against the route
# that shows the slots, and `--cache-ram 0`, which disables the prompt cache in RAM (8192 MiB by
# default). They do not turn everything off: `--cache-prompt` stays enabled by default, so a
# slot may keep its last prompt in memory and reuse it. `make llm-retention` reports what the
# server serves of a past request (docs/testing.md, The Model Service). The health route is
# `GET /health` (`tools/server/server.cpp`), which the server image's own HEALTHCHECK asks on
# port 8080, the port below. The model's path names the file of pins.env
# (docker/tests/test_llm_image.py holds the two equal).
CMD ["--model", "/models/qwen2.5-3b-instruct-q4_k_m.gguf", "--host", "0.0.0.0", "--port", "8080", "--jinja", "-c", "4096", "-t", "4", "--no-slots", "--cache-ram", "0"]

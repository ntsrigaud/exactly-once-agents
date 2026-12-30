# The build of the design documentation: docs/design/design.md to design.pdf, with the report's
# tools and options. docs/design/build.sh runs it. The last stage holds the PDF alone and is
# written to a directory (`--output type=local`), so no image is created and no container is
# started.
#
# The context is the repository, reduced by docs/design/Dockerfile.dockerignore.

# The first stage is that of docs/report/Dockerfile, line for line (docker/tests/test_design.py
# holds the two equal), so Docker's build cache serves both documents.
FROM docker.io/mambaorg/micromamba:2.10.0-ubuntu24.04@sha256:c3897a06f87c1c13f038188b3665a8c4162da62eac5109ae6a939d1e290dcefa AS tools
USER root
COPY environment.yml /tmp/environment.yml
RUN micromamba create --yes --prefix /opt/report --file /tmp/environment.yml
ENV PATH=/opt/report/bin:${PATH} \
    FONTCONFIG_PATH=/opt/report/etc/fonts
RUN set -eux; \
    pandoc --version; \
    tectonic --version; \
    rsvg-convert --version; \
    fc-match sans-serif

FROM tools AS pdf
COPY tools/pandoc/ /design/tools/pandoc/
COPY docs/design/design.md /design/docs/design/
COPY docs/design/figures/ /design/docs/design/figures/
COPY docs/report/check_log.sh /design/docs/design/
WORKDIR /design/docs/design
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
# The TeX files Tectonic downloads stay in the build cache, which the report's build uses too.
# check_log.sh fails the build when content left the text area of a page, too high or too wide.
ENV TECTONIC_CACHE_DIR=/var/cache/tectonic
RUN --mount=type=cache,target=/var/cache/tectonic \
    pandoc --defaults ../../tools/pandoc/report.yaml --output /design/design.pdf design.md 2>&1 \
      | tee /design/build.log; \
    bash check_log.sh /design/build.log

FROM scratch
COPY --from=pdf /design/design.pdf /design.pdf

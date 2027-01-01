# The build of the report: docs/submission/report.md to report.pdf, with the tools of
# environment.yml. docs/submission/build.sh runs it. The last stage holds the PDF alone and is
# written to a directory (`--output type=local`), so no image is created and no container is
# started.
#
# The context is the repository, reduced by docs/submission/Dockerfile.dockerignore.

# micromamba 2.10.0 on Ubuntu 24.04 (multi-arch index digest: amd64 and arm64)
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
COPY tools/pandoc/ /report/tools/pandoc/
COPY experiments/figures/*.svg /report/experiments/figures/
COPY docs/app/*.png /report/docs/app/
COPY docs/submission/figures/*.svg /report/docs/submission/figures/
COPY docs/submission/report.md docs/submission/references.bib docs/submission/check_log.sh /report/docs/submission/
# The report names its figures from its own directory, as a reader of the Markdown file does.
WORKDIR /report/docs/submission
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
# The TeX files Tectonic downloads stay in the build cache, so a second build takes seconds.
# check_log.sh fails the build when content left the text area of a page, too high or too wide.
ENV TECTONIC_CACHE_DIR=/var/cache/tectonic
RUN --mount=type=cache,target=/var/cache/tectonic \
    pandoc --defaults ../../tools/pandoc/report.yaml --output /report/report.pdf report.md 2>&1 \
      | tee /report/build.log; \
    bash check_log.sh /report/build.log

FROM scratch
COPY --from=pdf /report/report.pdf /report.pdf

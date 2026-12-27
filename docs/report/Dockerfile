# The build of the report: docs/report/report.md to report.pdf, with the tools of environment.yml.
# docs/report/build.sh runs it. The last stage holds the PDF alone and is written to a directory
# (`--output type=local`), so no image is created and no container is started.
#
# The context is the repository, reduced by docs/report/Dockerfile.dockerignore.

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
COPY docs/report/report.md docs/report/references.bib /report/docs/report/
# The report names its figures from its own directory, as a reader of the Markdown file does.
WORKDIR /report/docs/report
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
# The TeX files Tectonic downloads stay in the build cache, so a second build takes seconds.
# "Overfull \vbox" is content that ran off the foot of a page and is lost: it fails the build.
ENV TECTONIC_CACHE_DIR=/var/cache/tectonic
RUN --mount=type=cache,target=/var/cache/tectonic \
    pandoc --defaults ../../tools/pandoc/report.yaml --output /report/report.pdf report.md 2>&1 \
      | tee /report/build.log; \
    if grep -F 'Overfull \vbox' /report/build.log; then \
      echo 'error: content runs off a page (above)' >&2; \
      exit 1; \
    fi

FROM scratch
COPY --from=pdf /report/report.pdf /report.pdf

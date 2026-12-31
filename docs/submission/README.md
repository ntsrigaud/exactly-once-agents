# The Submission

An AI agent that crashes just after it charged a card, and is started again, can charge the card a second time. This project measures how often that happens with LangGraph, fixes it from outside the runtime, and shows both in an online café that runs on one machine. It is the term project of the course CSIEM0140 Distributed Systems.

- **What was handed in**: version v0.4.0 of the project, on 2026-12-31, as an archive, with the report of this folder and the video beside it.
- **The report**: `report.pdf` is the file that was handed in. It holds the experiment, the fix, and the design of the application, its tests and its use, in one document of 10 pages. The submitted archive has the report as `documents/report.pdf`, and not in this folder.
- **The video**: <https://youtu.be/pDyNkzvmQEY>

## Start the Application

In a clone made with Git, at its top:

```sh
make up
```

In the directory of the submitted archive, which has no Git history, the version is taken from the file `COMMIT`:

```sh
make up EOA_GIT_SHA=$(cat COMMIT)
```

On a machine without `make` or Python, this starts the same application from the archive:

```sh
sh scripts/reproduce.sh app
```

Then open `http://127.0.0.1:8000`. The first start downloads a language model of 2.1 GB, so plan about an hour for it. What your machine needs, what to do in the café and how to stop it is in the [README of the project](../../README.md).

## Build the Report

```sh
bash docs/submission/build.sh
```

This writes `docs/submission/out/report.pdf`, which Git ignores, and leaves `report.pdf` as it is.

- **The source**: `report.md`, with its references in `references.bib` and two drawings in `figures/`. The figure of the results comes from `experiments/figures/`. The pictures of the café are parts of those in `docs/app/`, cut out by the build: `crop` gives the left and the upper edge, the width and the height of a part, in pixels.
- **What it needs**: Docker with the buildx plugin, on x86_64 or arm64, and the network. No image is created and no container is started. The first build takes some minutes, a later one seconds.
- **The tools and the look**: `Dockerfile` installs the pinned tools of `environment.yml` and runs pandoc with the options of `tools/pandoc/`.
- **When it fails**: on any warning of pandoc's, and when content leaves the text area of a page, which TeX only warns about (`check_log.sh`).
- **The author**: `report.md` keeps placeholders for the name and the student number, and the build warns while they are there. Write both at the top of the file for a build, and do not commit them: `scripts/bundle.sh` refuses a bundle when any file but its report holds the number.
- **The length**: the course asks for 10 to 14 pages. `pdfinfo docs/submission/out/report.pdf` shows the count after `Pages`.
- **The numbers**: `docker/tests/test_report.py` compares the numbers of the report with the frozen results and with the code. It runs in `make docker-test`, which does not build the PDF.

# The Report

`report.md` is the project report and `references.bib` its references. One command builds the PDF, from any directory of a checkout:

```bash
bash docs/report/build.sh
```

The PDF is then `docs/report/out/report.pdf`. It is not committed: the sources are.

- **What it needs**: Docker with the buildx plugin, on x86_64 or arm64, and the network. pandoc, Tectonic and `rsvg-convert` are not needed on the host.
- **What it does**: `Dockerfile` installs the pinned tools of `environment.yml` (at the top of the repository) and runs pandoc with the options of `tools/pandoc/`. pandoc turns the figures of `experiments/figures/` from SVG into PDF with `rsvg-convert`, and Tectonic sets the text.
- **How long it takes**: about three minutes the first time, nearly all of it Tectonic's download of the TeX files. Docker's build cache keeps them, and a build after a change of the text took six seconds.
- **When it fails**: on any warning of pandoc's, such as a citation without an entry, and when TeX reports content that is too high for its page or at least one point too wide, which TeX only warns about (`check_log.sh`).
- **What it leaves**: the PDF and Docker's build cache. No image is created and no container is started.
- **What is pinned**: the base image by digest, and the four tools by version. The libraries they depend on are resolved by conda at the build, and Tectonic downloads the TeX files of its own bundle.
- **The author**: the build prints a warning while the `author` line at the top of `report.md` still holds the placeholder. Write the name and the student number there, build again, and do not commit the line: the number belongs in the two PDFs alone. `scripts/bundle.sh` gets it with `--student-number` and stops when any other file of the bundle holds it.
- **The length**: the course asks for 10 to 14 pages. `pdfinfo docs/report/out/report.pdf` shows the count after `Pages`.
- **The numbers**: `docker/tests/test_report.py` computes every number of the evaluation again from `experiments/results/`, and compares the references with the list that was checked. It runs in `make docker-test`, which does not build the PDF.

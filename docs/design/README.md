# The Design Documentation

`design.md` describes the application: what is asked of it, how it is built, what it stores and what it does not protect. It is a document of its own beside the report ([docs/report/](../report/README.md)), and its pages do not count towards the report's. One command builds the PDF, from any directory of a checkout:

```bash
bash docs/design/build.sh
```

The PDF is then `docs/design/out/design.pdf`. It is not committed: the sources are.

- **What it needs, and what it leaves**: the same as the report's build. It uses the report's tools (`environment.yml`), the report's options (`tools/pandoc/`) and the report's check of the log (`docs/report/check_log.sh`), so a change to one of these changes both PDFs.
- **When it fails**: on any warning of pandoc's, and when TeX reports content that leaves the text area of a page.
- **Who builds it**: a person, on a machine with Docker. No CI job builds it.
- **The author**: the build prints a warning while the `author` and `student-id` lines at the top of `design.md` still hold their placeholders. Write the name and the student number there and build again.
- **The names and the numbers**: `docker/tests/test_design.py` looks for every file, table, service, route and make target that `design.md` names, and compares its numbers with the code. It runs in `make docker-test`, which does not build the PDF.
- **The figures**: two SVG files in `docs/design/figures/`, written by hand in the style of `experiments/figures/`. The same test estimates the width of every text and fails when one may leave its box; look at the PDF after a change all the same.
- **What it leaves to other documents**: the decisions with their history are in `docs/adr/`, and what the course asks for is traced in `docs/guide-traceability.md`. `design.md` names neither.

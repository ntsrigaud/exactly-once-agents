"""`python -m eoa.app`: serve the web application (`eoa.app.server`)."""

import sys

from eoa.app.server import main

sys.exit(main(sys.argv[1:]))

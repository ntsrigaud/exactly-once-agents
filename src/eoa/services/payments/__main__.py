"""`python -m eoa.services.payments [health]`: serve the payments service, or check it."""

import sys

from eoa.services.server import main

sys.exit(main("payments", sys.argv[1:]))

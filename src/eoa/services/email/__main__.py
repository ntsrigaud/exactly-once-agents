"""`python -m eoa.services.email [health]`: serve the email service, or check it."""

import sys

from eoa.services.server import main

sys.exit(main("email", sys.argv[1:]))

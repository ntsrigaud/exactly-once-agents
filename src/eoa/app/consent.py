"""The consent text and its version (ADR 0012, Section 4).

The text is held here once; `tests/unit/app/test_app_consent.py` compares it with the ADR. A
change of the text is a new version and an amendment of the ADR.
"""

from __future__ import annotations

VERSION = "1"

TEXT = (
    "This application stores personal information about you on this computer only. It stores"
    " your username; a one-way hash of your password, never the password itself; and, for each"
    " payment you confirm, its amount and the email address you typed for the receipt, together"
    " with the records the agent and its services keep of that payment. The language model that"
    " reads your request runs on this computer, and your request is sent to no other machine."
    " No real payment is made and no real email is sent: the services only record them. Type"
    " only an email address you are allowed to use. Other users of this application cannot see"
    " your payments; the person who administers this computer can. You can delete your account"
    " and its data once your payments have finished; deletion is refused while one is still"
    " running and for one minute after it ends. Do you agree to this storage?"
)

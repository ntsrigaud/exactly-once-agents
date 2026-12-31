"""The consent text and its version (ADR 0012, Section 4; the text is ADR 0014's, Section 8).

The text is held here once; `tests/unit/app/test_app_consent.py` compares it with the ADR. A
change of the text is a new version and an amendment of the ADR. An account that agreed to an
older version stores nothing new: `POST /api/orders` refuses it.
"""

from __future__ import annotations

VERSION = "3"

TEXT = (
    "This application stores information about you on this computer only. It stores your"
    " username; a one-way hash of your password, never the password itself; the version of this"
    " text you agreed to and when; and a one-way hash of your login session. For each order you"
    " make, paid or not, it stores the products and the options you choose for them, such as the"
    " milk of a drink, their quantities and prices, the total, the times and the email address"
    " you give for the receipt. For each order you confirm, it also"
    " stores whether the fix was on, which failure was chosen, and the records the agent and its"
    " services keep of its payment. It stores your settings of the operations page: whether the"
    " fix is on, and the failure you chose for your next order. What you type to the assistant is"
    " read by a language model on this computer and is sent to no other computer. The application"
    " does not store it; the model may keep the last text it read in its memory until the"
    " application is stopped. No real payment is made, no real email is sent and no goods are"
    " delivered. The receipt's address may be another person's: give only an address you are"
    " allowed to use. Other users of this application cannot see your orders; the person who"
    " administers this computer can. You can delete your account, and your orders and settings go"
    " with it. Deletion is refused while a payment is running or its end is not known, and for"
    " one minute after it ends. Do you agree to this storage?"
)

"""What a typed text and the products shown before it may be, and the ids and the lifetime of a
proposal (ADR 0012, Section 2; ADR 0014, Section 5).

An order of the shop is a proposal that has lines (`eoa.app.orders`): it has a proposal's id and
can be confirmed for `LIFETIME_S`. The run it starts gets an id that says nothing of its user.
"""

from __future__ import annotations

import re
import secrets
from typing import TypeGuard

from eoa.model.wish import PRODUCTS_MAX
from eoa.shop.catalogue import MENU

# The longest typed text, in characters, and how long a proposal can be confirmed.
TEXT_MAX = 500
LIFETIME_S = 600

_PROPOSAL_ID = re.compile(r"[0-9a-f]{32}")


def valid_text(text: object) -> TypeGuard[str]:
    """Whether `text` can be given to the assistant: 1 to `TEXT_MAX` characters, not blank, and
    text that UTF-8 can encode. A lone surrogate, which JSON can carry, cannot be sent to the
    model service."""
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def valid_shown(shown: object) -> TypeGuard[list[str]]:
    """Whether `shown` can be what the page has just shown: at most as many products as a wish
    gives, each an id of the menu and there once. Those ids go to the model, and nothing else."""
    if not isinstance(shown, list) or len(shown) > PRODUCTS_MAX:
        return False
    known = all(isinstance(each, str) and each in MENU for each in shown)
    return known and len(set(shown)) == len(shown)


def new_proposal_id() -> str:
    return secrets.token_hex(16)


def is_proposal_id(value: str) -> bool:
    return _PROPOSAL_ID.fullmatch(value) is not None


def new_run_id() -> str:
    return f"app-{secrets.token_hex(16)}"

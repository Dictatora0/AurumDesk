"""One convention for receipts, expenses and signed cash flows, all in CNY."""

from decimal import Decimal as D
from typing import NamedTuple


class Settlement(NamedTuple):
    gross: D | None
    cash: D | None
    flow: D


def settle(side, amount, fee, basis="gross"):
    """Opening cost never spends budget. Net amounts already include charges."""
    if side == "opening":
        return Settlement(amount, amount, D(0))
    sign = -1 if side == "buy" else 1
    gross = amount + sign * fee if basis == "net" else amount
    cash = gross - sign * fee
    return Settlement(gross, cash, sign * cash)


def receipt(entry):
    amount = D(entry["amount"]) if entry["amount"] is not None else None
    return settle(entry["side"], amount, D(entry["fee"]), entry["basis"])

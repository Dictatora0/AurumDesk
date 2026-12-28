"""Fee tiers, trade sizes and cash-flow estimates. No market or storage I/O."""

from decimal import Decimal as D, ROUND_CEILING
from .core import check, money, number, plain, unit_cost
from .settlement import settle

ZERO = D(0)


class Fees:
    """Fixed fee by gross amount band plus commission with an optional floor."""

    def __init__(self, data):
        self.known = "fee" in data or "rate" in data
        self.rate = number(data.get("rate", "0"), "费率", 6, True)
        check(self.rate <= 100, "费率不能高于 100%")
        self.minimum = number(data.get("minimum_fee", "0"), "最低手续费", 2, True)
        self.bands = [(ZERO, number(data.get("fee", "0"), "固定费用", 2, True))]
        for tier in data.get("tiers", []):
            start = number(tier["from_amount"], "费用起点", 2)
            check(start > self.bands[-1][0], "费用起点须递增")
            self.bands.append((start, number(tier["fee"], "分档费用", 2, True)))

    def cost(self, gross):
        fixed = next(fee for start, fee in reversed(self.bands) if gross >= start)
        return fixed + max(self.minimum, D(money(gross * self.rate / 100)))

    def maximum(self, price, step, available, quantity_limit=None):
        # Cost is monotone *within* each band. A discount can make a larger
        # purchase affordable again, so search each band's intersection.
        if available <= 0:
            return ZERO
        unit = price * step
        upper = int((available + D(".005")) // unit)
        if quantity_limit is not None:
            upper = min(upper, int(quantity_limit // step))
        for index in reversed(range(len(self.bands))):
            start, fixed = self.bands[index]
            lo, hi = 0, upper
            while lo < hi:
                mid = (lo + hi + 1) // 2
                gross = D(money(mid * unit))
                commission = max(self.minimum, D(money(gross * self.rate / 100)))
                if gross + fixed + commission <= available:
                    lo = mid
                else:
                    hi = mid - 1
            gross = D(money(lo * unit))
            if gross and gross >= start:
                return step * lo
            # Gross is rounded half up to cents before selecting a fee band.
            if start:
                upper = min(upper, self.below_band(start, unit))
        return ZERO

    @staticmethod
    def below_band(start, unit):
        return (
            int(((start - D(".005")) / unit).to_integral_value(rounding=ROUND_CEILING))
            - 1
        )

    def sale_maximum(self, price, step, sellable):
        # Within each band commission grows by at most one cent per cent
        # of gross proceeds. Test the highest eligible lot in each band.
        upper = int(sellable // step)
        for start, _ in reversed(self.bands):
            gross = D(money(price * step * upper))
            if gross >= start and gross > self.cost(gross):
                return upper * step
            if start:
                upper = min(upper, self.below_band(start, price * step))
        return ZERO


def scenario(label, qty, price, fee, buy, held, cost, balances):
    gross = D(money(qty * price))
    charge = fee.cost(gross) if qty else ZERO
    cash = settle("buy" if buy else "sell", gross, charge).flow
    after = held + (qty if buy else -qty)
    profit = average = None
    if cost is not None:
        if buy:
            average = unit_cost(cost - cash, after)
        elif held and after >= 0:
            average = unit_cost(cost, held) if after else None
            if qty:
                profit = money(cash - cost * qty / held)
    # A sale never restores spending capacity automatically.
    remaining = {
        k: money(D(balances[k]) + (cash if buy else ZERO))
        if balances[k] is not None
        else None
        for k in ("total", "plan", "batch")
    }
    return dict(
        label=label,
        quantity=plain(qty),
        price=plain(price),
        gross=money(gross),
        fee=money(charge),
        cash=money(cash),
        quantity_after=plain(after),
        average_after=average,
        profit=profit,
        remaining=remaining,
        over_budget=bool(buy and any(v and D(v) < 0 for v in remaining.values())),
    )

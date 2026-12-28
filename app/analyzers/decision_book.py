"""Consistent account, market and budget data for a single decision."""

from datetime import datetime
from decimal import Decimal as D
from app.collectors.markets import DOM, SH
from app.ledger import budgets, projection
from app.ledger.core import plain
from app.ledger.performance import channel_balances, gold_details
from app.market import snapshot
from app.market_quality import CHANNEL_TTL, current_quote

ZERO = D(0)


def _local(at):
    return (
        datetime.fromtimestamp(at, SH)
        .replace(tzinfo=None)
        .isoformat(" ", timespec="seconds")
    )


def goals(db):
    return [
        dict(row) for row in db.execute("SELECT * FROM reduction_goals ORDER BY id")
    ]


class Book:
    """Share one market and ledger replay across all candidates on the page."""

    def __init__(self, db, now):
        self.db, self.now = db, now
        self.markets = snapshot(db, now)["items"]
        journal = projection.read(db)
        self.holdings = journal.holdings
        self.entries = journal.entries
        self.budget = budgets.summary(db, self.entries)
        self._gold = None
        self.goals = goals(db)
        self.channels = {}
        for row in db.execute(
            """SELECT * FROM channel_quotes WHERE revoked IS NULL
                                 AND at<=? AND created<=? ORDER BY at DESC,id DESC""",
            (_local(now), now),
        ):
            quotes = self.channels.setdefault(row["asset"], {})
            if row["channel"] in quotes:
                continue
            ts = int(datetime.fromisoformat(row["at"]).replace(tzinfo=SH).timestamp())
            state = "live" if 0 <= now - ts <= CHANNEL_TTL else "stale"
            quotes[row["channel"]] = dict(
                row, ts=ts, state=state, expires_at=ts + CHANNEL_TTL
            )

    def channel(self, asset, channel):
        options = self.channels.get(asset, {})
        if not channel and len(options) == 1:
            return next(iter(options.values()))
        return options.get(channel)

    @property
    def gold(self):
        if self._gold is None:
            self._gold = gold_details(self.entries)
        return self._gold

    def channel_quantity(self, asset, channel):
        if not channel or channel == "未分配":
            return ZERO
        holding = self.holdings.get(asset)
        if holding and holding.accounts:
            account = holding.accounts.get(channel)
            return account.quantity if account else ZERO
        return D((channel_balances(self.entries, asset) or {}).get(channel, 0))

    def reference(self, asset):
        symbol = asset if asset.startswith(("fund:", "etf:")) else DOM
        quote = current_quote(self.db, symbol, self.markets, self.now)
        if not quote:
            return dict(symbol=symbol, state="missing", price=None, id=None, ts=None)
        result = dict(quote)
        if result.get("price") is not None:
            result["price"] = plain(D(str(result["price"])))
        else:
            result.update(price=None, id=None, ts=None)
        if any((result.get(k) or 0) > self.now for k in ("ts", "known_at", "received")):
            result["state"] = "stale"
        return result

    def goal_status(self, goal, channel=""):
        holding = self.holdings.get(goal["asset"])
        held = holding.quantity if holding else ZERO
        value = D(goal["value"])
        q = self.channel(goal["asset"], goal["channel"] or channel)
        edge = peak = None
        if goal["kind"] == "cap":
            hit = held > value
            running = ZERO
            for entry in self.entries:
                if entry["key"] != goal["asset"]:
                    continue
                running += D(entry["quantity"]) * (-1 if entry["side"] == "sell" else 1)
                if running <= value:
                    edge = entry["id"]
        elif not q or not q["bid"] or q["state"] != "live":
            hit = None
        else:
            # Track the last observation outside the threshold. A later
            # recross is a new event even if the first one was deferred.
            drawdown = goal["kind"] == "drawdown"
            start = goal["created"] if drawdown else goal["created"] - CHANNEL_TTL
            rows = self.db.execute(
                """SELECT id,bid FROM channel_quotes WHERE asset=? AND channel=?
                AND revoked IS NULL AND bid IS NOT NULL AND at BETWEEN ? AND ?
                AND created<=? ORDER BY at,id""",
                (goal["asset"], q["channel"], _local(start), q["at"], self.now),
            )
            hit = None
            for row in rows:
                bid = D(row["bid"])
                if drawdown:
                    peak = max(peak or ZERO, bid)
                    hit = bid * 100 <= peak * (100 - value)
                else:
                    hit = bid >= value
                if not hit:
                    edge = row["id"]
        return dict(
            goal,
            hit=hit if goal["disabled"] is None else False,
            peak=plain(peak),
            edge=edge,
        )

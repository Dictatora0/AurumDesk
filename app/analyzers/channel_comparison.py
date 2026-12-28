"""Compare explicitly selected, user-confirmed investment gold quotes only."""

from datetime import datetime
from decimal import Decimal as D, localcontext

from app.collectors.markets import SH, SKEW
from app.ledger.core import check, money, number, plain
from .decision_book import CHANNEL_TTL
from app.ledger.settlement import settle


def compare_channels(db, request, now):
    qty = number(request.quantity, "克重")
    check(
        len({item.id for item in request.channels}) == len(request.channels),
        "同一渠道只能选择一次",
    )
    rows = []
    for item in request.channels:
        q = db.execute(
            """SELECT * FROM channel_quotes q WHERE q.id=? AND q.asset='gold'
        AND q.revoked IS NULL AND q.id=(
            SELECT id FROM channel_quotes WHERE asset='gold' AND channel=q.channel AND revoked IS NULL
            ORDER BY at DESC,id DESC LIMIT 1)""",
            (item.id,),
        ).fetchone()
        check(q and q["created"] <= now, "渠道报价已变化，请刷新后重新选择", 409)
        at = int(datetime.fromisoformat(q["at"]).replace(tzinfo=SH).timestamp())
        check(at <= q["created"], "报价时间异常")
        state = "ok" if 0 <= now - at <= CHANNEL_TTL else "stale"
        if q["ask"] and q["bid"] and D(q["ask"]) < D(q["bid"]):
            state = "inverted"
        rows.append(
            dict(
                id=item.id,
                channel=q["channel"],
                at=at,
                ask=q["ask"],
                bid=q["bid"],
                state=state,
            )
        )
    newest = max((row["at"] for row in rows if row["state"] == "ok"), default=0)
    for row, item in zip(rows, request.channels):
        if row["state"] == "ok" and newest - row["at"] > SKEW:
            row["state"] = "skew"
        with localcontext() as ctx:
            ctx.prec = 54

            def total(price, fee, sign):
                if not fee.strip() or not price or row["state"] != "ok":
                    return None
                gross = D(money(D(price) * qty))
                check(gross > 0, "成交金额不足一分")
                result = settle(
                    "buy" if sign == 1 else "sell",
                    gross,
                    number(fee, "总手续费", 2, True),
                ).cash
                check(result >= 0, "手续费超过卖出金额")
                return money(result)

            paid = total(row["ask"], item.buy_fee, 1)
            net = total(row["bid"], item.sell_fee, -1)
            row.update(
                paid=paid,
                net=net,
                spread=money(D(paid) - D(net)) if paid and net else None,
            )

    def best(field, fn):
        eligible = [r for r in rows if r[field] is not None]
        if len(eligible) < 2:
            return []
        optimum = fn(D(r[field]) for r in eligible)
        return [r["id"] for r in eligible if D(r[field]) == optimum]

    return dict(
        as_of=now,
        quantity=plain(qty),
        items=rows,
        best_buy=best("paid", min),
        best_sell=best("net", max),
    )

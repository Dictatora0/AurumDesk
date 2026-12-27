"""Compare user-defined alternatives at a single SQLite read point.

An estimate is not a fill. Even a saved decision cannot mutate balances,
reservations, holdings, plan links, notifications or monitoring state.
"""

import hashlib
import json
from collections import Counter
from datetime import datetime
from decimal import ROUND_CEILING, localcontext
from decimal import Decimal as D

from app.collectors.funds import CATALOG
from app.collectors.markets import DOM, SH
from app.ledger import budgets, store
from app.ledger.core import UNITS, check, money, number, plain, replay, text, unit_cost
from app.ledger.performance import gold_details
from app.market import snapshot
from app.monitoring.notification_detail import comparison, current_quote, quote_by_id
from app.monitoring.notifications import condition

ZERO = D(0)
CHANNEL_TTL = 300
RULE_VERSION = 1


def _local(at):
    return datetime.fromtimestamp(at, SH).replace(tzinfo=None).isoformat(" ", timespec="seconds")


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _asset(db, asset):
    # Include voided instruments so a historical decision can still be rechecked.
    check(
        asset == "gold"
        or asset in CATALOG
        or db.execute("SELECT 1 FROM ledger_entries WHERE asset=? LIMIT 1", (asset,)).fetchone(),
        "请核对标的、代码和份额类别",
    )
    return asset.split(":", 1)[0]


def goals(db):
    return [dict(row) for row in db.execute("SELECT * FROM reduction_goals ORDER BY id")]


def add_goal(db, asset, channel, kind, value, now):
    _asset(db, asset)
    channel = text(channel)
    value = number(value, "减仓条件", zero=kind == "cap")
    if kind == "drawdown":
        check(channel and value < 100, "请指定回收渠道，回撤百分数须小于 100")
    params = (asset, channel, kind, plain(value))
    check(
        not db.execute(
            """SELECT 1 FROM reduction_goals WHERE
        asset=? AND channel=? AND kind=? AND value=? AND disabled IS NULL""",
            params,
        ).fetchone(),
        "该条件已启用",
        409,
    )
    return db.execute(
        """INSERT INTO reduction_goals(asset,channel,kind,value,created)
        VALUES(?,?,?,?,?)""",
        (*params, now),
    ).lastrowid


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
        return int(((start - D(".005")) / unit).to_integral_value(rounding=ROUND_CEILING)) - 1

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


def _scenario(label, qty, price, fee, buy, held, cost, balances):
    gross = D(money(qty * price))
    charge = fee.cost(gross) if qty else ZERO
    cash = -gross - charge if buy else gross - charge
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
        k: money(D(balances[k]) + (cash if buy else ZERO)) if balances[k] is not None else None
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


class Book:
    """Share one market and ledger replay across all candidates on the page."""

    def __init__(self, db, now):
        self.db, self.now = db, now
        self.markets = snapshot(db, now)["items"]
        entries = store.active(db)
        self.holdings = replay(entries)
        self.entries = entries
        self.budget = budgets.summary(db, entries)
        self.gold = gold_details(entries)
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
            quotes[row["channel"]] = dict(row, ts=ts, state=state, expires_at=ts + CHANNEL_TTL)

    def channel(self, asset, channel):
        options = self.channels.get(asset, {})
        if not channel and len(options) == 1:
            return next(iter(options.values()))
        return options.get(channel)

    def channel_quantity(self, asset, channel):
        # Keep unknown origin separate. If any sale cannot be attributed to
        # its recorded channel, balances are unreliable until the asset clears.
        if not channel or channel == "未分配":
            return ZERO
        balances = Counter()
        reliable = True
        for entry in self.entries:
            if entry["key"] != asset:
                continue
            name = entry["channel"]
            balances[name] += D(entry["quantity"]) * (-1 if entry["side"] == "sell" else 1)
            if balances[name] < 0:
                reliable = False
            if not D(entry["balance"]):
                balances.clear()
                reliable = True
        return balances.get(channel, ZERO) if reliable else ZERO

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
            for entry in self.entries:
                if entry["key"] == goal["asset"] and D(entry["balance"]) <= value:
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
        return dict(goal, hit=hit if goal["disabled"] is None else False, peak=plain(peak), edge=edge)


def _event(book, data, blockers):
    if not data.get("event_id"):
        return None
    row = book.db.execute("SELECT * FROM alert_events WHERE id=?", (data["event_id"],)).fetchone()
    check(row, "找不到原始提醒", 404)
    spec = condition(row)
    quote = quote_by_id(book.db, row["quote_id"])
    event = dict(row, condition=spec, quote=quote)
    if "batches" in spec or (row["rule"] or "").startswith("plan:"):
        check(data["side"] == "buy" and data.get("batch_id"), "分批到价提醒须选择对应买入批次", 409)
        if "batches" in spec:
            check(any(b["id"] == data["batch_id"] for b in spec["batches"]), "批次不属于该次提醒", 409)
    if quote:
        asset = quote["symbol"] if quote["symbol"].startswith(("fund:", "etf:")) else "gold"
        check(data["asset"] == asset, "提醒标的与试算不符", 409)
    if not spec or not quote:
        blockers.append("原始提醒缺少依据，无法核验")
        return event
    current = comparison(book.db, event, book.markets, book.now)
    if "batches" in spec and data.get("batch_id"):
        current = next((b for b in current["batches"] if b["id"] == data["batch_id"]), None)
        check(current, "批次不属于该次提醒", 409)
    if not current["match"]:
        blockers.append(current.get("reason") or "原提醒条件已不满足")
    return event


def _signal(book, reference):
    # signals.py already persists the decision_engine flags with its buy signal.
    # Consume an actual matching observation. Never retrain, infer old flags or
    # repurpose that model for a sale or a different instrument.
    if reference["state"] != "live":
        return None
    row = book.db.execute(
        """SELECT id,timestamp,indicators FROM domestic_analysis_signals
        WHERE signal_type='buy' AND price_cny_per_gram=? AND timestamp>=? AND timestamp<?
        ORDER BY timestamp DESC,id DESC LIMIT 1""",
        (
            float(reference["price"]),
            datetime.fromtimestamp(reference["ts"]).isoformat(" "),
            datetime.fromtimestamp(book.now + 1).isoformat(" "),
        ),
    ).fetchone()
    if not row or not row["indicators"]:
        return None
    try:
        info = json.loads(row["indicators"])
    except ValueError:
        return None
    if not isinstance(info, dict) or "entry_ready" not in info:
        return None
    return dict(
        id=row["id"],
        at=row["timestamp"],
        entry_ready=info["entry_ready"],
        regime=info.get("regime"),
        risk_flags=info.get("risk_flags") or [],
        **{
            k: info[k]
            for k in (
                "probability_source",
                "probability_samples",
                "probability_horizon_days",
                "probability_reason",
                "probability_span",
                "probability_version",
            )
            if k in info
        },
    )


def _physical_step(book, channel, sellable, step, blockers):
    # A fully sold bar of one size must not constrain later deposits, or
    # cancel an unrelated coin just because its weight happens to match.
    lots = Counter()
    for entry in book.gold["lots"]:
        if entry["channel"] != channel or entry["form"] not in ("bar", "coin"):
            continue
        pieces = int(entry["pieces"])
        spec = (entry["form"], D(entry["purity"]), D(entry["quantity"]) / pieces)
        lots[spec] += pieces * (-1 if entry["side"] == "sell" else 1)
        if lots[spec] < 0:
            blockers.append("请核对实物批次和可售件数")
            return
    weights = {spec[2] for spec, count in lots.items() if count}
    if not weights:
        return
    if len(weights) != 1:
        blockers.append("请核对实物批次和可售件数")
        return
    weight = weights.pop()
    if step and (step % weight or sellable > weight * sum(lots.values()) or sellable % weight):
        blockers.append("请按可售整件克重和件数试算")


def preview(db, data, now, *, book=None):
    with localcontext() as ctx:
        ctx.prec = 54
        return _preview(book or Book(db, now), dict(data))


def _channel_price(book, data, goal, blockers):
    asset, buy = data["asset"], data["side"] == "buy"
    channel = text(data.get("channel")) or (goal and goal["channel"]) or ""
    quote = book.channel(asset, channel)
    if quote:
        channel = quote["channel"]
    if channel:
        data["channel"] = channel
    actual = quote and quote["ask" if buy else "bid"]
    if "price" in data:
        blockers.append("仅为假设报价")
    if not actual:
        blockers.append("缺少渠道买价" if buy else "缺少渠道回收价")
    elif quote["state"] != "live":
        blockers.append("渠道报价已过期")
    price = number(data["price"], "假设价格") if "price" in data else D(actual) if actual else None
    limit = number(data["limit"], "渠道限价") if "limit" in data else None
    if limit and any(
        (p > limit if buy else p < limit) for p in (price, D(actual) if actual else None) if p is not None
    ):
        blockers.append("渠道未到价")
    return channel, quote, price


def _buy_room(book, data, batch, ref, held, qty, support, blockers):
    asset, channel = data["asset"], data.get("channel", "")
    if not batch:
        blockers.append("未指定个人买入批次，仅供手动试算")
    else:
        target = batch["target"]
        if batch["reason"]:
            blockers.append(batch["reason"])
        if ref["state"] == "live":
            if D(ref["price"]) <= D(target):
                support.append("参考价已达到批次目标")
            else:
                blockers.append("参考价未到价")
    room = None
    for g in book.goals:
        if g["asset"] != asset or g["disabled"] is not None:
            continue
        if g["kind"] == "cap":
            available = max(ZERO, D(g["value"]) - held)
            room = min(room, available) if room is not None else available
            if not room or qty and qty > room:
                blockers.append("买入后超过自定持仓上限")
        if held and book.goal_status(g, channel)["hit"]:
            blockers.append("买入与减仓条件冲突")
    return room


def _sale_goal(book, goal, channel, ref, support, blockers):
    if not goal:
        blockers.append("未指定减仓条件，仅供手动试算")
    else:
        goal = book.goal_status(goal, channel)
        if goal["disabled"] is not None:
            blockers.append("减仓条件已停用")
        elif goal["channel"] and goal["channel"] != channel:
            blockers.append("减仓条件指定渠道不符")
        elif goal["hit"]:
            support.append("已达到本人设置的减仓条件")
        else:
            blockers.append("减仓条件未满足" if goal["hit"] is False else "缺少核对减仓条件的有效报价")
        if (
            goal["hit"]
            and ref["state"] == "live"
            and any(
                b["asset"] == goal["asset"] and not b["reason"] and D(ref["price"]) <= D(b["target"])
                for b in book.budget["batches"]
            )
        ):
            blockers.append("买入与减仓条件冲突")
    return goal


def _sale_limit(book, data, held, qty, step, price, fees, blockers):
    channel = data.get("channel", "")
    sellable = maximum = None
    if not held:
        blockers.append("该标的无持仓")
    if "sellable" not in data:
        blockers.append("缺少已确认的可卖数量")
    else:
        sellable = number(data["sellable"], "可卖数量", zero=True)
        if sellable > held:
            blockers.append("可卖数量超过已确认持仓")
        if sellable > book.channel_quantity(data["asset"], channel):
            blockers.append("可卖数量超过该渠道已确认持仓，未分配部分仅供试算")
        if data["asset"] == "gold":
            _physical_step(book, channel, sellable, step, blockers)
        if step and price and fees.known:
            maximum = fees.sale_maximum(price, step, min(held, sellable))
            if not maximum:
                blockers.append("可卖数量不足一个交易单位或费用过高")
    if qty and (qty > held or sellable is not None and qty > sellable):
        blockers.append("试算数量超过可卖数量")
    return sellable, maximum


def _compare(qty, price, fees, buy, held, cost, balances, sellable, step, change, blockers):
    alternatives = []
    scenario = None
    if qty and price and fees.known and (buy or sellable is not None and qty <= min(held, sellable)):

        def calculate(label, size, unit_price=price):
            return _scenario(label, size, unit_price, fees, buy, held, cost, balances)

        scenario = calculate("本次试算", qty)
        if D(scenario["gross"]) <= 0:
            blockers.append("成交金额不足一分")
        if not buy and D(scenario["cash"]) <= 0:
            blockers.append("费用不低于预计回款")
        if scenario["over_budget"]:
            blockers.append("含费金额超出可用额度")
        alternatives.append(calculate("不买入" if buy else "不减仓", ZERO))
        if buy and step:
            alternatives.append(calculate("多一个交易单位", qty + step))
        if change:
            for direction, sign in (("上涨", 1), ("下跌", -1)):
                alternatives.append(
                    calculate(direction + plain(change) + "%", qty, price * (1 + sign * change / 100))
                )
    return scenario, alternatives


def _preview(book, data):
    side, asset = data["side"], data["asset"]
    buy = side == "buy"
    kind = _asset(book.db, asset)
    check(not (buy and data.get("goal_id") or not buy and data.get("batch_id")), "条件与交易方向不符")
    budget = book.budget
    batch = next((b for b in budget["batches"] if b["id"] == data.get("batch_id")), None)
    goal = next((g for g in book.goals if g["id"] == data.get("goal_id")), None)
    check(not data.get("batch_id") or batch and batch["asset"] == asset, "请核对批次和标的", 409)
    check(not data.get("goal_id") or goal and goal["asset"] == asset, "请核对减仓条件和标的", 409)
    plan = next((p for p in budget["plans"] if batch and p["id"] == batch["plan_id"]), None)
    balances = dict(
        total=budget["balance"],
        plan=plan and plan["balance"],
        batch=batch and batch["balance"],
        available=batch and batch["available"],
    )
    holding = book.holdings.get(asset)
    held, cost = (holding.quantity, holding.cost) if holding else (ZERO, ZERO)
    support, risks, blockers = [], [], []
    event = _event(book, data, blockers)
    ref = book.reference(asset)
    if ref["state"] != "live":
        blockers.append("参考价缺失或已降级")
    signal = _signal(book, ref) if buy and asset == "gold" else None
    if signal and signal["risk_flags"]:
        risks.append("当前买入分析存在风险提示")
    if signal and signal["entry_ready"]:
        support.append("同价买入分析已有入场确认，仅作参考")
    if cost is None:
        risks.append("持仓成本未知，无法核算收益及均价")
    if asset == "gold" and not store.gold_enabled(book.db) and store.previous_position(book.db):
        blockers.append("旧持仓尚未核对")
    channel, quote, price = _channel_price(book, data, goal, blockers)
    fees = Fees(data)
    if not fees.known:
        blockers.append("缺少手续费，免手续费请填零")
    step = number(data["step"], "最小交易单位") if "step" in data else None
    qty = number(data["quantity"], "试算数量") if "quantity" in data else None
    if kind == "jewelry":
        if buy or step not in (None, D(1)) or qty not in (None, D(1)):
            blockers.append("首饰仅支持按已登记编号整件回收")
        step = D(1)
        data.setdefault("step", "1")
    if not step:
        blockers.append("缺少最小交易单位")
    if kind == "etf" and step and step % 1:
        blockers.append("场内基金须按整份核对交易单位")
    change = number(data.get("change_pct", "5"), "价格变化百分比", 6, True)
    check(change < 100, "价格变化幅度须低于 100%")
    pending = [o for o in budget["pending"] if o["asset"] == asset]
    if pending:
        risks.append("待确认申购仅预留金额，未计入份额")
    sellable = maximum = None
    target = None
    if buy:
        title = "加仓试算" if held else "首次买入试算"
        target = batch and batch["target"]
        room = _buy_room(book, data, batch, ref, held, qty, support, blockers)
        if batch and price and fees.known and step:
            maximum = fees.maximum(price, step, D(batch["available"]), room)
            if not maximum:
                blockers.append("可用额度不足一个交易单位")
    else:
        title = "减仓试算"
        goal = _sale_goal(book, goal, channel, ref, support, blockers)
        if goal and goal["kind"] == "price":
            target = goal["value"]
        sellable, maximum = _sale_limit(book, data, held, qty, step, price, fees, blockers)
    capacity = maximum if not blockers else None
    if not qty:
        blockers.append("请填写试算数量")
    elif step and qty % step:
        blockers.append("数量不符合最小交易单位")
    scenario, alternatives = _compare(
        qty, price, fees, buy, held, cost, balances, sellable, step, change, blockers
    )
    result = dict(
        rule_version=RULE_VERSION,
        inputs=data,
        asset=asset,
        side=side,
        title=title,
        ledger_version=budget["version"],
        event=event,
        reference=ref,
        channel_quote=quote,
        batch=batch,
        plan=plan,
        goal=goal,
        target=target,
        signal=signal,
        unit=UNITS[kind],
        quantity=plain(held),
        cost=money(cost),
        average=unit_cost(cost, held),
        sellable=plain(sellable),
        balances=balances,
        pending_count=len(pending),
        support=support,
        risks=risks,
        blockers=list(dict.fromkeys(blockers)),
        invalid_if=["报价过期或更新", "账本变化", "批次或目标状态变化"],
        hypothetical_max=plain(maximum),
        max_quantity=plain(capacity) if not qty or not blockers else None,
        executable_quantity=None if blockers else plain(qty),
        scenario=scenario,
        alternatives=alternatives,
    )
    return dict(result, id=None, as_of=book.now, digest=hashlib.sha256(_json(result).encode()).hexdigest())


def _trigger(result):
    data = result["inputs"]
    return _json([data.get(key) for key in ("asset", "side", "event_id", "batch_id", "goal_id")])


def _original(row):
    return dict(json.loads(row["result"]), id=row["id"], as_of=row["visible_at"])


def save(db, result, *, automatic=False):
    data = result["inputs"]
    trigger = _trigger(result)
    db.execute(
        """INSERT INTO decision_snapshots
        (trigger_key,digest,visible_at,ledger_version,event_id,asset,side,inputs,result,automatic)
        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(trigger_key,digest) DO NOTHING""",
        (
            trigger,
            result["digest"],
            result["as_of"],
            result["ledger_version"],
            data.get("event_id"),
            data["asset"],
            data["side"],
            _json(data),
            _json(result),
            automatic,
        ),
    )
    row = db.execute(
        "SELECT * FROM decision_snapshots WHERE trigger_key=? AND digest=?", (trigger, result["digest"])
    ).fetchone()
    return _original(row)


def _attention(result):
    # Do not generate a new item on every tick while the same reasons apply.
    return (
        result["title"],
        result["blockers"],
        result["support"],
        result["risks"],
        result["inputs"].get("channel"),
        result["target"],
        (result["goal"] or {}).get("edge"),
    )


def _candidates(book):
    for batch in book.budget["batches"]:
        ref = book.reference(batch["asset"])
        if ref["state"] != "live" or D(ref["price"]) > D(batch["target"]):
            continue
        if book.db.execute(
            """SELECT 1 FROM plan_batches b JOIN plans p ON p.id=b.plan_id
                        WHERE b.id=? AND b.completion IS NULL AND NOT p.paused""",
            (batch["id"],),
        ).fetchone():
            data = dict(side="buy", asset=batch["asset"], batch_id=batch["id"])
            event = book.db.execute(
                """SELECT max(event_id) FROM plan_hits WHERE batch_id=?""", (batch["id"],)
            ).fetchone()[0]
            if event:
                data["event_id"] = event
            yield data
    for goal in book.goals:
        h = book.holdings.get(goal["asset"])
        if h and h.quantity and book.goal_status(goal)["hit"]:
            yield dict(side="sell", asset=goal["asset"], goal_id=goal["id"])


def _has_valid_outcome(db, key):
    row = db.execute(
        """SELECT 1 FROM decision_outcomes o LEFT JOIN ledger_entries l ON l.id=o.trade_id
           WHERE o.decision_id=? AND (o.reason IS NOT NULL OR l.state='active')""",
        (key,),
    ).fetchone()
    return row is not None


def _handled_manual_id(db, trigger, result):
    # A quote tick can change the digest before the first display without
    # changing why the user deferred or acted on this particular input.
    attention = _attention(result)
    rows = db.execute(
        """SELECT s.id,s.result FROM decision_snapshots s
           WHERE s.trigger_key=? AND s.inputs=? AND s.automatic=0
             AND EXISTS (SELECT 1 FROM decision_outcomes WHERE decision_id=s.id)
           ORDER BY s.id""",
        (trigger, _json(result["inputs"])),
    )
    for row in rows:
        if _attention(json.loads(row["result"])) == attention and _has_valid_outcome(db, row["id"]):
            return row["id"]
    return None


def discover(db, now):
    book = Book(db, now)
    items = []
    for data in _candidates(book):
        result = preview(db, data, now, book=book)
        # Remember the actual snapshot selected when this reason first
        # appeared, including a matching manual save reused by save().
        trigger = _trigger(result)
        prior = db.execute(
            """SELECT s.* FROM decision_displays d JOIN decision_snapshots s ON s.id=d.snapshot_id
               WHERE d.trigger_key=?""",
            (trigger,),
        ).fetchone()
        if prior and _attention(_original(prior)) == _attention(result):
            selected = prior["id"]
        else:
            selected = _handled_manual_id(db, trigger, result) if prior is None else None
            if selected is None:
                selected = save(db, result, automatic=True)["id"]
            db.execute(
                """INSERT INTO decision_displays(trigger_key,snapshot_id) VALUES(?,?)
                   ON CONFLICT(trigger_key) DO UPDATE SET snapshot_id=excluded.snapshot_id""",
                (trigger, selected),
            )
        if _has_valid_outcome(db, selected):
            continue
        items.append(dict(result, id=selected))
    return items


def history(db, before_id=None):
    rows = db.execute(
        """SELECT * FROM decision_snapshots WHERE id<?
                         ORDER BY id DESC LIMIT 50""",
        (before_id or 2**63 - 1,),
    )
    return [
        dict(
            id=r["id"],
            asset=r["asset"],
            side=r["side"],
            visible_at=r["visible_at"],
            automatic=bool(r["automatic"]),
            title=json.loads(r["result"])["title"],
            event_id=r["event_id"],
            ledger_version=r["ledger_version"],
        )
        for r in rows
    ]


def _row(db, key):
    row = db.execute("SELECT * FROM decision_snapshots WHERE id=?", (key,)).fetchone()
    check(row, "未找到留存的判断", 404)
    return row


def detail(db, key, now):
    row = _row(db, key)
    original = _original(row)
    current = preview(db, original["inputs"], now)
    changes = []
    for field, label in (
        ("ledger_version", "账本版本"),
        ("reference", "参考报价"),
        ("channel_quote", "渠道报价"),
        ("batch", "计划批次"),
        ("goal", "减仓条件"),
        ("balances", "剩余额度"),
        ("quantity", "持仓数量"),
        ("average", "持仓均价"),
        ("blockers", "限制条件"),
        ("executable_quantity", "可执行数量"),
        ("scenario", "试算结果"),
    ):
        if original.get(field) != current.get(field):
            changes.append(label + "已变化")
    expired = original.get("digest") != current["digest"]
    if expired and not changes:
        changes.append("判断依据已变化")
    outcomes = [
        dict(r, valid=r["trade_id"] is None or r["state"] == "active")
        for r in db.execute(
            """SELECT o.*,l.state FROM decision_outcomes o LEFT JOIN ledger_entries l
                      ON l.id=o.trade_id WHERE decision_id=? ORDER BY o.id""",
            (key,),
        )
    ]
    return dict(
        id=key,
        visible_at=row["visible_at"],
        automatic=bool(row["automatic"]),
        original=original,
        current=current,
        expired=expired,
        changes=changes,
        outcomes=outcomes,
    )


def outcome(db, key, trade_id, reason, now):
    row = _row(db, key)
    reason = text(reason, 200)
    check(bool(trade_id) != bool(reason), "请选择一笔成交或填写暂缓原因")
    sequence = None
    if trade_id:
        trade = db.execute(
            """SELECT l.*,t.batch_id FROM ledger_entries l LEFT JOIN trade_links t
            ON t.trade_id=l.id WHERE l.id=? AND l.state='active'""",
            (trade_id,),
        ).fetchone()
        check(
            trade and trade["asset"] == row["asset"] and trade["side"] == row["side"],
            "请核对成交版本、标的和方向",
            409,
        )
        check(
            _local(row["visible_at"]) <= trade["at"] <= _local(now),
            "成交时间须在判断可见之后且不晚于当前时间",
            409,
        )
        inputs = json.loads(row["inputs"])
        channel = json.loads(trade["data"])["channel"]
        check(not inputs.get("channel") or channel == inputs["channel"], "成交渠道不匹配", 409)
        check(
            not trade["batch_id"] or not inputs.get("batch_id") or inputs["batch_id"] == trade["batch_id"],
            "成交已归入其他批次",
            409,
        )
        check(
            not db.execute("SELECT 1 FROM decision_outcomes WHERE trade_id=?", (trade_id,)).fetchone(),
            "该成交版本已关联",
            409,
        )
        sequence = trade["sequence"]
    idx = db.execute(
        """INSERT INTO decision_outcomes(decision_id,created,trade_id,sequence,reason)
                     VALUES(?,?,?,?,?)""",
        (key, now, trade_id, sequence, reason or None),
    ).lastrowid
    return dict(id=idx, decision_id=key)

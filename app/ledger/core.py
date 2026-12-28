"""Exact decimal inputs and deterministic chronological replay for a personal account."""

from dataclasses import dataclass, field
from .settlement import receipt
from datetime import datetime
from decimal import Decimal, localcontext, ROUND_HALF_UP
import re
from app.collectors.markets import SH

D = Decimal
ZERO = D(0)
KINDS = {"gold": "投资金", "jewelry": "首饰", "etf": "黄金 ETF", "fund": "联接基金"}
UNITS = {"gold": "克", "jewelry": "件", "etf": "份", "fund": "份"}
SIDES = {"buy": "买入", "sell": "卖出", "opening": "期初"}
FIELDS = set(
    "kind side at quantity amount unit_price channel external_id fee basis code share item weight purity craft note unit form pieces premium".split()
)


class LedgerError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def check(ok, message, status=422):
    if not ok:
        raise LedgerError(message, status)


def text(value, limit=80):
    if value is None:
        return ""
    check(isinstance(value, (str, int, float)), "请使用文本或数字")
    value = str(value).strip()
    check(
        len(value) <= limit and not any(ord(c) < 32 for c in value),
        "文本过长或包含控制字符",
    )
    return value


def number(value, label, places=8, zero=False):
    raw = text(value)
    check(
        re.fullmatch(
            (
                r"[0-9]{1,12}(?:\.[0-9]{1," + str(places) + "})?"
                if places
                else r"[0-9]{1,12}"
            ),
            raw,
        ),
        f"{label}格式不正确，最多 {places} 位小数",
    )
    x = D(raw)
    check(x > 0 or zero, f"{label}须大于零")
    return x


def when(v):
    try:
        dt = datetime.fromisoformat(text(v).replace("/", "-"))
    except ValueError as exc:
        raise LedgerError("时间格式应为年-月-日 时:分:秒") from exc
    check(1900 <= dt.year <= datetime.now(SH).year + 1, "日期超出可登记范围")
    dt = dt.astimezone(SH) if dt.tzinfo else dt.replace(tzinfo=SH)
    check(1900 <= dt.year and dt <= datetime.now(SH), "日期超出可登记范围")
    return dt.replace(tzinfo=None, microsecond=0).isoformat(" ")


def plain(n):
    if n is None:
        return None
    s = format(n, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def money(n):
    if n is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 54
        x = n.quantize(D("0.01"), rounding=ROUND_HALF_UP)
        return format(x if x else abs(x), "f")


def unit_cost(cost, quantity):
    if not quantity or cost is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 54
        return plain(
            (cost / quantity).quantize(D("0.00000001"), rounding=ROUND_HALF_UP)
        )


def normalize(raw):
    check(not (set(raw) - FIELDS), "存在不支持的字段")
    kind = text(raw.get("kind"))
    side = text(raw.get("side"))
    check(kind in KINDS and side in SIDES, "请选择资产类别和方向")
    at = when(raw.get("at"))
    check(text(raw.get("unit")) in ("", UNITS[kind]), "单位与资产不符")
    q = number(raw.get("quantity"), "数量")
    if kind == "etf":
        check(q == q.to_integral_value(), "场内 ETF 请按整份登记，联接基金可填小数份额")
    fee = number(raw.get("fee") if text(raw.get("fee")) else "0", "手续费", 2, True)
    basis = text(raw.get("basis")) or "gross"
    check(basis in ("gross", "net"), "金额口径不明")
    opening = side == "opening"
    if opening:
        check(not fee, "期初成本已包含费用，手续费请填零或留空")
    amount = (
        number(raw["amount"], "金额", 2, opening) if text(raw.get("amount")) else None
    )
    price = None
    if text(raw.get("unit_price")):
        check(opening or basis == "gross", "成交单价只适用于未含手续费的金额")
        price = number(
            raw["unit_price"], "单位成本" if opening else "成交单价", zero=opening
        )
        with localcontext() as ctx:
            ctx.prec = 54
            calculated = D(money(q * price))
        check(not price or calculated, "按单价折算不足半分，请核对数量和单价")
        check(calculated < D("1e12"), "折算金额超过 12 位整数，请核对数量和单价")
        check(amount is None or amount == calculated, "单价、数量和金额不一致")
        amount = calculated
    check(
        opening or (amount is not None and amount > 0),
        "交易必须有正数金额或单价",
    )
    if amount is not None:
        if side == "sell" and basis == "gross":
            check(fee <= amount, "卖出手续费不能大于成交额")
        if side == "buy" and basis == "net":
            check(fee < amount, "实付金额应大于手续费")
    entry = dict(
        kind=kind,
        side=side,
        at=at,
        quantity=plain(q),
        amount=money(amount),
        fee=money(fee),
        basis=basis,
        channel=text(raw.get("channel")),
        external_id=text(raw.get("external_id")),
        note=text(raw.get("note"), 300),
        unit=UNITS[kind],
        key=kind,
        name=KINDS[kind],
    )
    # Keep the input for corrections. Dividing the rounded amount by quantity
    # cannot recover the price the user entered, especially for fractional grams.
    if price is not None:
        entry["unit_price"] = plain(price)
    if kind in ("etf", "fund"):
        code = text(raw.get("code"))
        share = text(raw.get("share")).upper()
        check(re.fullmatch("[0-9]{6}", code), "基金代码须为 6 位数字")
        check(
            (kind == "etf" and not share) or re.fullmatch("[A-Z0-9]{1,8}", share),
            "请填写份额类别，例如 A 或 C",
        )
        from app.collectors.funds import CATALOG

        key = f"{kind}:{code}:{share}"
        check(
            key in CATALOG or all(i.code != code for i in CATALOG.values()),
            "基金代码与资产类型或份额类别不符",
        )
        entry.update(
            code=code,
            share=share,
            key=f"{kind}:{code}:{share}",
            name=f"{KINDS[kind]} {code} {share}".strip(),
        )
    elif kind == "gold":
        form = text(raw.get("form"))
        check(form in {"", "bank", "online", "bar", "coin"}, "投资金品种无效")
        if form:
            entry["form"] = form
        if form in {"bar", "coin"}:
            pieces = number(raw.get("pieces"), "件数", 0)
            purity = number(raw.get("purity"), "纯度百分比", 6)
            check(purity <= 100, "纯度不能超过 100%")
            entry.update(pieces=plain(pieces), purity=plain(purity))
            if text(raw.get("premium")):
                entry["premium"] = money(
                    number(raw["premium"], "含在总额内的溢价", 2, True)
                )
                check(
                    amount is None or D(entry["premium"]) <= amount, "溢价不能高于总额"
                )
    elif kind == "jewelry":
        item = text(raw.get("item"), 48)
        check(q == 1 and item, "首饰须按单件录入并填写唯一编号")
        entry.update(item=item, key="jewelry:" + item, name=item)
        if side != "sell":
            weight = number(raw.get("weight"), "首饰毛重", 6)
            purity = number(raw.get("purity"), "纯度百分比", 6)
            check(purity <= 100, "纯度填写大于 0 且不超过 100 的百分数")
            craft = number(
                raw.get("craft") if text(raw.get("craft")) else "0", "工费", 2, True
            )
            check(amount is None or craft <= amount, "工费已含在金额中，不能高于金额")
            entry.update(weight=plain(weight), purity=plain(purity), craft=money(craft))
    return entry


def duplicate_key(e):
    return tuple(
        e[k]
        for k in ("key", "side", "at", "quantity", "amount", "fee", "basis", "channel")
    )


@dataclass
class Holding:
    asset: dict
    quantity: D = ZERO
    cost: D | None = ZERO
    realized: D | None = ZERO
    fees: D = ZERO
    last_trade: str = ""
    last_id: int = 0
    accounts: dict = field(default_factory=dict)
    pieces: dict = field(default_factory=dict)
    opening_id: int | None = None
    form: str = ""

    def track_product(self, entry, qty):
        if self.quantity == 0:
            self.form = entry.get("form", "")
        form = entry.get("form", "")
        if form and self.form and form != self.form:
            raise LedgerError(
                "同一账户的投资金品种不同，请选择对应账户或另起账户名", 409
            )
        if self.form in ("coin", "bar") or form in ("coin", "bar"):
            check(form == self.form, "请核对实物品种、件数和成色", 409)
            pieces = int(entry["pieces"])
            spec = (form, D(entry["purity"]), qty / pieces)
            count = self.pieces.get(spec, 0) + (
                -pieces if entry["side"] == "sell" else pieces
            )
            check(count >= 0, "卖出件数超过该品种、成色和克重的持仓", 409)
            self.pieces[spec] = count

    def apply(self, e):
        qty = D(e["quantity"])
        fee = D(e["fee"])
        cash = receipt(e).cash
        if e["side"] == "opening":
            self.opening_id = e["id"]
        if e.get("account_id") is not None and e["kind"] == "gold":
            self.track_product(e, qty)
        e["cash"] = money(cash)
        e["profit"] = None
        e["transferred"] = None
        if e["side"] == "sell":
            if self.quantity < qty:
                raise LedgerError(
                    f"卖出数量超过当时的持仓，该账户还差 {plain(qty - self.quantity)} {e['unit']}",
                    409,
                )
            if self.cost is not None:
                transferred = (
                    self.cost
                    if self.quantity == qty
                    else self.cost * qty / self.quantity
                )
                e["transferred"] = money(transferred)
                e["profit"] = money(cash - transferred)
                self.cost -= transferred
                if self.realized is not None:
                    self.realized += cash - transferred
            else:
                self.realized = None
            self.quantity -= qty
            if not self.quantity:
                self.cost = ZERO
        else:
            if e["kind"] == "jewelry":
                check(
                    not self.last_trade, "首饰编号已使用，请为每件首饰分配唯一编号", 409
                )
            self.cost = None if self.cost is None or cash is None else self.cost + cash
            self.quantity += qty
        self.fees += fee
        self.last_trade = e["at"]
        self.last_id = max(self.last_id, e["id"])
        e.update(
            balance=plain(self.quantity),
            remaining_cost=money(self.cost),
            average=unit_cost(self.cost, self.quantity),
        )


def position_key(e):
    # Jewelry has its own immutable item ID and can be redeemed at another shop.
    return (e["key"], None if e["kind"] == "jewelry" else e.get("account_id"))


def aggregate(positions):
    """Keep the public instrument keys for prices and plans, after realizing each account."""
    result = {}
    for (key, account), pos in positions.items():
        if account is None:
            result[key] = pos
            continue
        h = result.setdefault(key, Holding(pos.asset))
        h.accounts[pos.asset["channel"]] = pos
        h.quantity += pos.quantity
        h.fees += pos.fees
        h.cost = None if h.cost is None or pos.cost is None else h.cost + pos.cost
        h.realized = (
            None
            if h.realized is None or pos.realized is None
            else h.realized + pos.realized
        )
        h.last_trade = max(h.last_trade, pos.last_trade)
        h.last_id = max(h.last_id, pos.last_id)
    return result


def replay(entries):
    holdings = {}
    external = set()
    fingerprints = {}
    opening = {}
    with localcontext() as ctx:
        ctx.prec = 54
        for entry in sorted(entries, key=lambda e: (e["at"], e["sequence"])):
            key = position_key(entry)
            h = holdings.setdefault(key, Holding(entry))
            ext = (entry["channel"], entry["external_id"])
            fingerprint = duplicate_key(entry)
            try:
                if entry["side"] == "opening":
                    check(not h.last_trade, "期初必须是该资产最早且唯一的起始记录", 409)
                    opening[key] = entry["at"]
                else:
                    check(
                        entry["at"] > opening.get(key, ""),
                        "交易须晚于期初截止时间",
                        409,
                    )
                if ext[1]:
                    check(ext not in external, "该渠道的成交编号已存在", 409)
                    external.add(ext)
                prior = fingerprints.get(fingerprint)
                check(
                    prior is None or (ext[1] and prior),
                    "疑似重复，请核对或填写不同成交编号",
                    409,
                )
                fingerprints[fingerprint] = ext[1]
                h.apply(entry)
            except LedgerError as err:
                where = (
                    "第 " + str(entry["line"]) + " 行"
                    if entry.get("line")
                    else "流水 #" + str(entry["id"])
                )
                raise LedgerError(
                    f"{where} · {entry['name']} · {err}", err.status
                ) from err
        return aggregate(holdings)

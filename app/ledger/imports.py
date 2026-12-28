"""Read bounded CSV/XLSX documents, reconcile without writes, then confirm atomically."""

import base64
import csv
from datetime import datetime
from decimal import Decimal as D
from io import BytesIO, StringIO
from pathlib import Path
import hashlib
import json
import secrets
import time
from zipfile import ZipFile

from app.local_store import snapshot, connect
from config import settings
from .core import (
    LedgerError,
    check,
    normalize,
    replay,
    duplicate_key,
    position_key,
    money,
    SIDES,
    KINDS,
    text,
)
from . import store, budgets

COLUMNS = dict(
    kind="类别",
    side="方向",
    at="成交时间",
    quantity="数量",
    unit="单位",
    unit_price="单价",
    amount="金额",
    fee="手续费",
    basis="金额口径",
    channel="渠道",
    external_id="成交编号",
    code="基金代码",
    share="份额类别",
    item="首饰编号",
    weight="毛重",
    purity="纯度百分比",
    craft="工费",
    note="备注",
    currency="币种",
)
ACCOUNT_GOLD = {"银行积存金": "bank", "积存金": "bank", "互联网黄金": "online"}
OPENING_PRICES = {"均克价": "克", "持仓均克价": "克", "每份成本": "份"}
TYPES = {
    **{v: k for k, v in KINDS.items()},
    "ETF": "etf",
    "黄金ETF": "etf",
    "黄金联接基金": "fund",
    **dict.fromkeys(ACCOUNT_GOLD, "gold"),
    "金条": "gold",
    "黄金首饰": "jewelry",
}
ACTIONS = {v: k for k, v in SIDES.items()}
BASES = {
    "未含手续费": "gross",
    "未含费": "gross",
    "含手续费": "net",
    "已含费": "net",
    "实付实收": "net",
}
MAX_ROWS = 3000


def template(fmt):
    if fmt == "csv":
        return (",".join(COLUMNS.values()) + "\r\n").encode("utf-8-sig")
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    from openpyxl.styles import Font, PatternFill

    out = BytesIO()
    book = Workbook()
    sheet = book.active
    sheet.title = "交易账本"
    sheet.append(list(COLUMNS.values()))
    sheet.freeze_panes = "A2"
    sheet.row_dimensions[1].height = 26
    for i, cell in enumerate(sheet[1], 1):
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="173D35")
        col = sheet.column_dimensions[get_column_letter(i)]
        col.width = 24 if i in (3, 11, 14, 18) else 16
        if i in (11, 12, 14):
            col.number_format = "@"
    book.save(out)
    return out.getvalue()


def lines(data, xlsx):
    if not xlsx:
        try:
            decoded = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded = data.decode("gb18030")
        yield from csv.reader(StringIO(decoded, newline=""), strict=True)
        return
    from openpyxl import load_workbook

    with ZipFile(BytesIO(data)) as archive:
        check(
            len(archive.infolist()) <= 160
            and sum(z.file_size for z in archive.infolist()) <= 16 * 1024**2,
            "工作簿过大，请只保留交易明细",
        )
    book = load_workbook(
        BytesIO(data), read_only=True, data_only=False, keep_links=False
    )
    try:
        check(len(book.worksheets) == 1, "请保留一张交易工作表")
        sheet = book.worksheets[0]
        check(
            (sheet.max_column or 0) <= 50 and (sheet.max_row or 0) <= MAX_ROWS + 1,
            "表格超出 3000 行或 50 列",
        )
        sheet.reset_dimensions()
        for i, row in enumerate(sheet.iter_rows(), 1):
            out = []
            for cell in row:
                check(
                    cell.data_type not in ("f", "e"),
                    f"第 {i} 行含公式或错误值，请粘贴为值",
                )
                value = cell.value
                if isinstance(value, datetime):
                    value = value.isoformat(" ")
                if isinstance(value, float):
                    value = format(D(str(value)), "f")
                out.append("" if value is None else str(value))
            yield out
    finally:
        book.close()


def read(raw, xlsx):
    rows = []
    try:
        for i, row in enumerate(lines(raw, xlsx), 1):
            check(i <= MAX_ROWS + 1 and len(row) <= 50, "表格超出 3000 行或 50 列")
            if any(str(v).strip() for v in row):
                rows.append((i, [x.strip() for x in row]))
    except LedgerError:
        raise
    except Exception as exc:
        raise LedgerError("文件无法读取，请检查格式、表头和编码") from exc
    check(len(rows) >= 2, "文件需要表头和至少一行数据")
    headers = rows.pop(0)[1]
    check(
        all(headers)
        and len(headers) == len(set(headers))
        and all(len(h) <= 80 for h in headers),
        "表头必须非空且唯一",
    )
    return headers, rows


def parse(headers, rows, mapping):
    check(set(mapping) <= COLUMNS.keys(), "字段映射不正确")
    mapped = {
        k: mapping.get(k, next((v for v in (name, k) if v in headers), ""))
        for k, name in COLUMNS.items()
    }
    prices = [h for h in headers if h in OPENING_PRICES]
    if not mapped["unit_price"] and "unit_price" not in mapping and len(prices) == 1:
        mapped["unit_price"] = prices[0]
    used = [v for v in mapped.values() if v]
    check(
        len(set(used)) == len(used) and set(used) <= set(headers), "列映射重复或不存在"
    )
    entries = []
    errors = []
    for i, values in rows:
        try:
            check(len(values) <= len(headers), "数据列数超过表头")
            record = dict(zip(headers, values))
            r = {k: record.get(v, "") for k, v in mapped.items() if v}
            if r.get("kind") in ACCOUNT_GOLD:
                r["form"] = ACCOUNT_GOLD[r["kind"]]
            for k, lookup in (("kind", TYPES), ("side", ACTIONS), ("basis", BASES)):
                r[k] = lookup.get(r.get(k), r.get(k, ""))
            currency = r.pop("currency", "").upper()
            check(
                currency in ("", "CNY", "RMB", "人民币"),
                "币种须为人民币，请核对实际人民币金额",
            )
            check(r.get("unit"), "请指定数量单位")
            price_column = mapped["unit_price"]
            if r["side"] == "opening":
                # A blank template price must not silently discard an extra cost column.
                extra = [h for h in prices if h not in used and record.get(h)]
                if extra:
                    check(
                        len(extra) == 1 and not r.get("unit_price"),
                        "期初有多列单价，请仅保留一列",
                    )
                    price_column = extra[0]
                    r["unit_price"] = record[price_column]
            if r.get("unit_price") and price_column in OPENING_PRICES:
                unit = OPENING_PRICES[price_column]
                check(
                    r["side"] == "opening" and r["unit"] == unit,
                    f"该成本列仅用于按{unit}登记期初，买卖请使用成交单价或金额",
                )
            if r["side"] != "opening":
                check(r.get("fee"), "手续费不明，免手续费请填 0")
                check(r.get("channel"), "请填写交易渠道")
                if r.get("amount") and not r.get("unit_price"):
                    check(r["basis"], "按金额导入时请填写金额口径")
            entries.append(dict(line=i, entry=normalize(r)))
        except LedgerError as err:
            errors.append(f"第 {i} 行 · {err}")
    return mapped, entries, errors


def reconcile(existing, items, replace):
    by_id = {(e["channel"], e["external_id"]): e for e in existing if e["external_id"]}
    known = {duplicate_key(e): e for e in existing}
    openings = {position_key(e): e for e in existing if e["side"] == "opening"}
    pending = []
    errors = []
    skipped = []
    overlap = {}
    for item in items:
        e = item["entry"]
        line = item["line"]
        ext = (e["channel"], e["external_id"])
        match = by_id.get(ext) if ext[1] else None
        if match:
            # Legacy rows kept only the rounded amount and generic gold kind.
            if any(
                value != match.get(k)
                for k, value in e.items()
                if k not in ("unit_price", "form") or k in match
            ):
                errors.append(f"第 {line} 行 · 同渠道成交编号对应的内容不同")
            else:
                skipped.append(line)
            continue
        previous = known.get(duplicate_key(e))
        if previous and (not e["external_id"] or not previous["external_id"]):
            errors.append(f"第 {line} 行 · 疑似重复，请核对并补充成交编号")
            continue
        if ext[1]:
            by_id[ext] = e
        known[duplicate_key(e)] = e
        opening = openings.get(position_key(e))
        if opening and e["at"] <= opening["at"]:
            if not replace or e["side"] == "opening":
                errors.append(
                    f"第 {line} 行 · 与期初重叠，请选择核对替换或调整截止时间"
                )
            else:
                overlap[position_key(e)] = opening
        pending.append(item)
    replaced = []
    if errors:
        return pending, skipped, replaced, errors
    seq = max((r["sequence"] for r in existing), default=0)
    candidates = [
        dict(**it["entry"], line=it["line"], id=-n, sequence=seq + n)
        for n, it in enumerate(pending, 1)
    ]
    try:
        for key, opening in overlap.items():
            prior = [
                e
                for e in candidates
                if position_key(e) == key and e["at"] <= opening["at"]
            ]
            h = replay(prior)[opening["key"]]
            cost = opening["amount"]
            label = f"第 {prior[0]['line']} 行起 · {opening['name']}"
            if D(opening["quantity"]) != h.quantity:
                errors.append(
                    f"{label} · 期初数量 {opening['quantity']}，流水结余 {h.quantity}"
                )
            elif opening["kind"] == "jewelry" and any(
                h.asset[k] != opening[k] for k in ("weight", "purity")
            ):
                errors.append(f"{label} · 期初毛重或纯度与历史不符，请核对同一件首饰")
            elif cost is not None and money(h.cost) != cost:
                delta = D(money(h.cost)) - D(cost)
                errors.append(
                    f"{label} · 期初成本 {cost}，流水结余 {money(h.cost)}，差额 {delta:+.2f} 元"
                )
            else:
                replaced.append(
                    dict(
                        id=opening["id"],
                        name=opening["name"],
                        quantity=opening["quantity"],
                        at=opening["at"],
                        old_cost=cost,
                        new_cost=money(h.cost),
                    )
                )
        if not errors:
            remove = {r["id"] for r in replaced}
            replay([e for e in existing if e["id"] not in remove] + candidates)
    except LedgerError as err:
        errors.append(str(err))
    return pending, skipped, replaced, errors


def preview(name, content, mapping, replace):
    try:
        raw = base64.b64decode(content, validate=True)
    except ValueError as exc:
        raise LedgerError("文件编码无效") from exc
    suffix = Path(name).suffix.lower()
    check(
        suffix in (".csv", ".xlsx") and len(raw) <= 4 * 1024**2,
        "仅支持 4 MB 以内的 CSV 和 XLSX 文件",
    )
    digest = hashlib.sha256(raw).hexdigest()
    with connect() as db:
        done = db.execute(
            "SELECT 1 FROM ledger_imports WHERE file_hash=? AND confirmed IS NOT NULL",
            (digest,),
        ).fetchone()
    if done:
        return dict(added=0, errors=[], skipped=[], replaced=[], rows=[], already=True)
    headers, lines_in = read(raw, suffix == ".xlsx")
    mapped, items, errors = parse(headers, lines_in, mapping)
    now = int(time.time())
    with connect(write=True) as db:
        store.bind_accounts(db, [item["entry"] for item in items], preview=True)
        todo, skip, replaced, conflicts = reconcile(store.active(db), items, replace)
        errors += conflicts
        answer = dict(
            matches=budgets.pending_matches(
                db, [dict(it["entry"], line=it["line"]) for it in todo]
            ),
            columns=COLUMNS,
            headers=headers,
            mapping=mapped,
            rows=todo,
            added=len(todo),
            errors=errors,
            skipped=skip,
            replaced=replaced,
        )
        db.execute(
            "DELETE FROM ledger_imports WHERE confirmed IS NULL AND created<?",
            (now - 86400,),
        )
        if not errors and todo:
            token = secrets.token_hex(20)
            payload = dict(rows=todo, replaced=replaced)
            db.execute(
                "INSERT INTO ledger_imports VALUES(?,?,?,?,?,?,NULL)",
                (
                    token,
                    digest,
                    text(Path(name).name, 200),
                    now,
                    store.version(db),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            answer["token"] = token
    return answer


def confirm(token, approved, matches=()):
    def batch(db):
        row = db.execute(
            "SELECT * FROM ledger_imports WHERE token=?", (token,)
        ).fetchone()
        check(row, "预览不存在，请重新选择文件", 409)
        if row["confirmed"]:
            return None
        check(row["created"] >= time.time() - 86400, "预览已过期，请重新选择文件", 409)
        store.require_version(db, row["version"])
        return json.loads(row["payload"])

    with connect() as db:
        if not batch(db):
            return dict(added=0)
    path = Path(settings.database_path)
    snapshot(path, path.parent / "backups" / f"before-import-{time.time_ns()}.db")
    with connect(write=True) as db:
        data = batch(db)
        if not data:
            return dict(added=0)
        store.activate(db, [it["entry"] for it in data["rows"]], approved)
        now = int(time.time())
        for op in data["replaced"]:
            db.execute(
                "UPDATE ledger_entries SET state='replaced',changed=? WHERE id=? AND state='active'",
                (now, op["id"]),
            )
        inserted = {
            item["line"]: store.insert(
                db, item["entry"], batch=token, line=item["line"]
            )
            for item in data["rows"]
        }
        for match in matches:
            check(match.line in inserted, "请核对匹配行", 409)
            budgets.match_order(
                db, match.order_id, inserted[match.line], match.accept_difference
            )
        out = store.finish(db)
        db.execute("UPDATE ledger_imports SET confirmed=? WHERE token=?", (now, token))
        return dict(added=len(data["rows"]), **out)

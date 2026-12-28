"""Read-only journal projections. Prices, time and reservations are never cached here."""

from collections import defaultdict, OrderedDict
from dataclasses import dataclass, field
from decimal import localcontext
from threading import Lock

from app.local_store import preference
from . import store
from .core import aggregate, money, plain, position_key, replay, unit_cost

_LOCK = Lock()
_BOOKS = OrderedDict()
RULES = 1


@dataclass(frozen=True)
class Projection:
    revision: int
    rewrite: int
    entries: tuple
    holdings: dict
    groups: dict
    partitions: dict

    _days: dict = field(default_factory=dict)

    def before_day(self, day):
        if not self.entries or self.entries[-1]["at"][:10] < day:
            return self.holdings
        if day not in self._days:
            # replay decorates its input. Never mutate a snapshot already being read.
            prior = replay([e.copy() for e in self.entries if e["at"][:10] < day])
            self._days[day] = prior
        return self._days[day]

    def accounts(self):
        return [
            dict(
                account_id=h.asset["account_id"],
                channel=h.asset["channel"],
                key=key,
                name=h.asset["name"],
                unit=h.asset["unit"],
                form=h.form,
                quantity=plain(h.quantity),
                cost=money(h.cost),
                realized=money(h.realized),
                average=unit_cost(h.cost, h.quantity),
                opening_id=h.opening_id,
            )
            for key, total in self.holdings.items()
            for h in total.accounts.values()
        ]


def build(rows, revision, rewrite, previous):
    """Writes validate the complete journal. Reuse unchanged partitions on reads."""
    groups = defaultdict(list)
    for row in rows:
        groups[position_key(row)].append(row)
    if previous is None:
        totals = replay(rows)
        partitions = {
            k: totals[k[0]].accounts[group[0]["channel"]]
            if k[1] is not None
            else totals[k[0]]
            for k, group in groups.items()
        }
    else:
        partitions = {}
        decorated = {}
        for k, group in groups.items():
            old = previous.groups.get(k)
            if (
                old
                and len(old) == len(group)
                and all(a["id"] == b["id"] for a, b in zip(old, group))
            ):
                groups[k] = old
                partitions[k] = previous.partitions[k]
                decorated.update((e["id"], e) for e in old)
            else:
                current = replay(group)[k[0]]
                partitions[k] = (
                    current.accounts[group[0]["channel"]]
                    if k[1] is not None
                    else current
                )
        rows = [decorated.get(row["id"], row) for row in rows]
        with localcontext() as ctx:
            ctx.prec = 54
            totals = aggregate(partitions)
    return Projection(revision, rewrite, tuple(rows), totals, dict(groups), partitions)


def read(db):
    """Only publish committed snapshots. Entry data is append-only, changes get new IDs."""
    book_id = preference(db, "ledger_id")
    if not book_id or db.total_changes:
        return build(store.active(db), -1, -1, None)
    revision, rewrite = db.execute(
        "SELECT revision,rewrite FROM journal_clock"
    ).fetchone()
    key = (db.execute("PRAGMA database_list").fetchone()[2], book_id, RULES)
    with _LOCK:
        old = _BOOKS.get(key)
    if old and old.revision == revision:
        return old
    if old and (old.revision > revision or old.rewrite != rewrite):
        old = None
    result = build(store.active(db), revision, rewrite, old)
    with _LOCK:
        current = _BOOKS.get(key)
        if not current or current.revision <= revision:
            _BOOKS[key] = result
            _BOOKS.move_to_end(key)
            while len(_BOOKS) > 2:
                _BOOKS.popitem(last=False)
    return result


def transaction_page(snapshot, asset=None, side=None, offset=0, limit=30, channel=None):
    rows = snapshot.entries
    if asset or side or channel is not None:
        rows = [
            e
            for e in rows
            if (not asset or e["key"] == asset)
            and (not side or e["side"] == side)
            and (channel is None or e["channel"] == channel)
        ]
    total = len(rows)
    end = max(0, total - offset)
    return dict(total=total, offset=offset, items=rows[max(0, end - limit) : end][::-1])

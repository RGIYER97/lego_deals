"""Select current US discounts for the set cards without changing alert or grading rules."""

import csv
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from io import StringIO

from pydantic import TypeAdapter

from deals import D, Settings, cents, clean
from tracker import (
    DAY,
    MIN_ALERT_DISCOUNT,
    MIN_ALERT_PIECES,
    Discount,
    current_quotes,
    observations,
    price_source,
)

SORTS = (
    "Recommended",
    "Biggest discount",
    "Most saved",
    "Biggest store gap",
    "Lowest price",
    "Newest check",
    "Price per piece",
)


@dataclass(frozen=True)
class Filters:
    search: str = ""
    themes: tuple[str, ...] = ()
    stores: tuple[str, ...] = ()
    budget: D | None = None
    pieces: int = 0
    percent: int = 0
    savings: int = 0
    min_gap: D | None = None
    delivered: bool = False
    thresholds: bool = False
    verified: bool = False
    trusted: bool = False
    watchlist: bool = False
    tracked_low: bool = False
    sort: str = SORTS[0]


_search = TypeAdapter(Filters)


def saved_searches(db):
    return {
        name: _search.validate_json(data)
        for name, data in db.execute("SELECT name, filters FROM saved_searches ORDER BY name")
    }


def save_search(db, name, filters, *, replace=False):
    name = name.strip()
    if not 1 <= len(name) <= 60:
        raise ValueError("Enter a search name of 1 to 60 characters.")
    with db:
        result = db.execute(
            "INSERT INTO saved_searches(name,filters) VALUES(?,?) "
            "ON CONFLICT(name) DO UPDATE SET filters=excluded.filters WHERE ?",
            (name, _search.dump_json(filters).decode(), replace),
        )
        if not result.rowcount:
            raise ValueError("That name is already saved. Choose another or select Replace.")


def remove_search(db, name):
    with db:
        db.execute("DELETE FROM saved_searches WHERE name=?", (name,))


@dataclass
class Pick(Discount):
    other_store: str = ""
    other_price: D | None = None
    daily_lows: tuple[tuple[str, D], ...] = ()

    @property
    def at_low(self):
        # Require repeat observations on separate dates. Item history excludes partial charges.
        return len(self.daily_lows) >= 2 and (self.offer.total or self.offer.price) <= min(
            price for _, price in self.daily_lows
        )

    @property
    def gap(self):
        if self.other_price is not None:
            return self.other_price - self.price


def checkout_total(pick, extra):
    """Simulate only charges missing from the known cost. Never change a stored offer."""
    if pick.offer.total is not None:
        return pick.offer.total
    if extra is None:
        return None
    amount = D(str(extra))
    if not amount.is_finite() or amount < 0 or amount != cents(amount):
        raise ValueError("Use a nonnegative amount with at most two decimal places.")
    return pick.price + amount


def offers(entries, now, cfg: Settings):
    """Use every known mandatory charge, leaving incomplete totals explicitly provisional."""
    picks = []
    stores = defaultdict(dict)
    for item, offer, result, _, origin, seen in current_quotes(entries, now):
        # Known disqualifiers belong in the review queue. Missing information remains filterable.
        if (
            (offer.condition == "Complete used" and not cfg.used)
            or offer.protected is False
            or (offer.positive is not None and offer.positive < cfg.positive)
            or (offer.feedback is not None and offer.feedback < cfg.feedback)
            or any(" complaints (" in flag for flag in offer.concerns)
        ):
            continue
        price = offer.price + (offer.shipping or 0) + (offer.fees or 0)
        saved = item.msrp - price
        if 0 < saved < item.msrp * D(".70"):
            pick = Pick(item, offer, result, price, saved, 100 * saved / item.msrp, origin, seen)
            picks.append(pick)
            prices = stores[item.number, price_basis(pick)]
            prices[offer.market] = min(price, prices.get(offer.market, price))

    # Keep the comparison independent of filters. A budget or store selection can hide a cheaper offer.
    for pick in picks:
        prices = stores[pick.item.number, price_basis(pick)]
        alternatives = (
            (price, market) for market, price in prices.items() if market != pick.offer.market
        )
        pick.other_price, pick.other_store = min(alternatives, default=(None, ""))
        yield pick


def attach_history(db, quotes, now):
    """Daily minimum by condition and price basis, across all stores in the last 30 days."""
    daily = defaultdict(list)
    for table, delivered in (("history", True), ("item_history", False)):
        rows = db.execute(
            f"""SELECT number,condition,date(seen,'unixepoch','localtime') AS day,
                MIN(CAST(price AS REAL)) FROM {table}
                WHERE seen BETWEEN ? AND ? GROUP BY number,condition,day ORDER BY day""",
            (now - 30 * DAY, now),
        )
        for number, condition, day, low in rows:
            daily[number, condition, delivered].append((day, D(str(low))))
    for m in quotes:
        m.daily_lows = tuple(daily[m.item.number, m.offer.condition, m.offer.total is not None])


HIDE_OPTIONS = ("Until the price drops", "For 7 days", "Until I restore it")


def hide_set(db, number, duration, now, basis="", price=None):
    if duration not in HIDE_OPTIONS:
        raise ValueError("Choose a hiding period.")
    if duration == HIDE_OPTIONS[0] and (not basis or price is None or price <= 0):
        raise ValueError("A comparable price is required.")
    with db:
        db.execute(
            "INSERT OR REPLACE INTO hidden_sets(number,duration,stamp,basis,price) VALUES(?,?,?,?,?)",
            (number, duration, now, basis, str(price) if price is not None else None),
        )


def restore_set(db, number):
    with db:
        db.execute("DELETE FROM hidden_sets WHERE number=?", (number,))


def hidden_sets(db, quotes, now):
    """Apply persistent preferences to Top picks only. Never change watch or alert state."""
    hidden = {
        n: (mode, stamp, basis, price)
        for n, mode, stamp, basis, price in db.execute(
            "SELECT number,duration,stamp,basis,price FROM hidden_sets ORDER BY stamp DESC,number"
        )
    }
    expired = {
        n
        for n, (mode, stamp, _, _) in hidden.items()
        if mode == HIDE_OPTIONS[1] and now >= stamp + 7 * DAY
    }
    for m in quotes:
        n = m.item.number
        if n in hidden:
            mode, _, basis, price = hidden[n]
            if mode == HIDE_OPTIONS[0] and price_basis(m) == basis and m.price < D(price):
                expired.add(n)
    if expired:
        with db:
            for n in expired:
                mode, stamp, _, _ = hidden.pop(n)
                db.execute(
                    "DELETE FROM hidden_sets WHERE number=? AND stamp=? AND duration=?",
                    (n, stamp, mode),
                )
    return hidden


def price_basis(match):
    """Compare like charges so missing shipping can never look like a price cut."""
    offer = match.offer
    return f"{offer.condition}/{offer.shipping is not None}/{offer.fees is not None}"


@dataclass(frozen=True)
class Visit:
    stamp: int
    prices: dict[str, dict[str, dict[str, str]]]

    def change(self, match):
        stores = self.prices.get(match.item.number)
        if stores is None:
            return "New deal"
        store = stores.get(match.offer.market)
        if store is None:
            return "New store"
        prior = store.get(price_basis(match))
        if prior is not None and match.price < D(prior):
            return f"Down ${D(prior) - match.price:,.2f}"
        return ""


def start_visit(db, quotes, stamp, *, mark_seen=False):
    """Keep one unfiltered snapshot on disk and a fixed comparison in each browser session."""
    prices = {}
    for m in quotes:
        store = prices.setdefault(m.item.number, {}).setdefault(m.offer.market, {})
        key = price_basis(m)
        if key not in store or m.price < D(store[key]):
            store[key] = str(m.price)

    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT visited, prices FROM finder_visit WHERE id=1").fetchone()
        # An empty scan (for example, expired feeds) should not erase the last real visit.
        if prices:
            db.execute(
                "INSERT OR REPLACE INTO finder_visit VALUES(1,?,?)",
                (stamp, json.dumps(prices)),
            )
    if row and not mark_seen:
        return Visit(row[0], json.loads(row[1]))
    return Visit(stamp, prices)


def meets_size_and_discount(m):
    return m.item.pieces >= MIN_ALERT_PIECES and m.percent >= MIN_ALERT_DISCOUNT


def seller_meets_minimums(o, cfg):
    return bool(
        o.seller
        and o.positive is not None
        and o.positive >= cfg.positive
        and o.feedback is not None
        and o.feedback >= cfg.feedback
    )


def shortlist(quotes, cfg, filters=Filters(), watched=()):
    """Filter individual quotes, then choose a representative for each set and store."""
    terms = clean(filters.search).split()
    groups = defaultdict(list)
    for m in quotes:
        item, offer = m.item, m.offer
        if (
            (filters.stores and offer.market not in filters.stores)
            or (filters.themes and item.theme not in filters.themes)
            or (filters.watchlist and item.number not in watched)
            or (filters.budget is not None and m.price > filters.budget)
            or item.pieces < filters.pieces
            or m.percent < filters.percent
            or m.saved < filters.savings
            or (filters.min_gap is not None and (m.gap is None or m.gap < filters.min_gap))
            or (filters.delivered and offer.total is None)
            or (filters.thresholds and m.price > cfg.ceiling(item.msrp))
            or (filters.verified and not item.verified)
            or (filters.trusted and not seller_meets_minimums(offer, cfg))
            or (filters.tracked_low and not m.at_low)
        ):
            continue
        if terms:
            text = clean(f"{item.number} {item.name} {item.theme}")
            if not all(term in text for term in terms):
                continue
        groups[item.number].append(m)

    rank = ranking(cfg, filters.sort)
    picks = []
    for group in groups.values():
        stores = {}
        for m in sorted(group, key=rank):
            stores.setdefault(m.offer.market, m)
        picks.append(list(stores.values()))
    return sorted(picks, key=lambda group: rank(group[0]))


def comparison_groups(groups, quotes, cfg, filters, watched):
    """Keep the winning card first, and restore rivals hidden by the price comparison filters."""
    if filters.min_gap is None and not filters.tracked_low:
        return groups
    alternatives = shortlist(
        quotes, cfg, replace(filters, min_gap=None, tracked_low=False, sort="Lowest price"), watched
    )
    by_set = {group[0].item.number: group for group in alternatives}
    result = []
    for group in groups:
        markets = {m.offer.market for m in group}
        rivals = by_set[group[0].item.number]
        result.append(group + [m for m in rivals if m.offer.market not in markets])
    return result


def ranking(cfg, sort):
    def priority(m):
        return (
            not m.result.qualifies,
            not meets_size_and_discount(m),
            m.price > cfg.ceiling(m.item.msrp),
            -m.percent,
            -m.saved,
        )

    order = {
        "Recommended": priority,
        "Biggest discount": lambda m: -m.percent,
        "Most saved": lambda m: -m.saved,
        "Biggest store gap": lambda m: -m.gap if m.gap is not None else D("Infinity"),
        "Lowest price": lambda m: m.price,
        "Newest check": lambda m: -m.seen,
        "Price per piece": lambda m: m.price / m.item.pieces,
    }[sort]

    def rank(m):
        return (
            order(m),
            m.price,
            m.offer.total is None,
            not m.result.qualifies,
            m.origin != "LEGO US Sale",
            -m.result.score,
            -m.seen,
            m.item.number,
            m.offer.market,
        )

    return rank


def changes_since(groups, visit, rank):
    """Lead with the changed store while keeping other stores available for comparison."""
    new, drops = [], []
    for group in groups:
        first_new = first_drop = None
        for m in group:
            change = visit.change(m)
            if change.startswith("New") and first_new is None:
                first_new = m
            elif change.startswith("Down") and first_drop is None:
                first_drop = m
        for lead, results in ((first_new, new), (first_drop, drops)):
            if lead is not None:
                results.append([lead, *(m for m in group if m is not lead)])
    for results in (new, drops):
        results.sort(key=lambda group: rank(group[0]))
    return new, drops


def export_picks(groups, cfg, visit):
    """Export exactly one card per visible set in its displayed order."""

    def safe_text(value):
        # Keep external store and catalog text from being interpreted as spreadsheet formulas.
        if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
            return "'" + value
        return value

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Set",
            "Name",
            "Theme",
            "Pieces",
            "Store",
            "Condition",
            "Known cost USD",
            "Item USD",
            "Shipping USD",
            "Fees USD",
            "Delivered USD",
            "Retail USD",
            "Launch MSRP verified",
            "Savings USD",
            "Off percent",
            "Target USD",
            "Other store",
            "Other cost USD",
            "At tracked low",
            "History basis",
            "Days tracked",
            "Since last visit",
            "Seller",
            "Positive percent",
            "Feedback score",
            "Status",
            "Source",
            "Checked",
            "Link",
        ]
    )
    for group in groups:
        m = group[0]
        item, o = m.item, m.offer
        row = [
            item.number,
            item.name,
            item.theme,
            item.pieces,
            o.market,
            o.condition,
            m.price,
            o.price,
            o.shipping,
            o.fees,
            o.total,
            item.msrp,
            item.verified,
            m.saved,
            round(m.percent, 2),
            cfg.ceiling(item.msrp),
            m.other_store,
            m.other_price,
            m.at_low if len(m.daily_lows) >= 2 else None,
            "Item" if o.total is None else "Delivered",
            len(m.daily_lows),
            visit.change(m) if visit else "",
            o.seller,
            o.positive,
            o.feedback,
            m.result.grade,
            price_source(o, m.origin),
            datetime.fromtimestamp(m.seen, UTC).isoformat(),
            o.url,
        ]
        writer.writerow([safe_text(v) if isinstance(v, str) else v for v in row])
    return output.getvalue().encode("utf-8-sig")


def previous_lows(db, group):
    """Compute before opening the dialog, while the dashboard connection is still open."""
    lows = {}
    for m in group:
        rows = observations(db, m.item.number, m.offer.condition, m.seen - 1, m.offer.total is None)
        lows[m.offer.market] = min(
            (price for seen, price in rows if seen >= m.seen - 30 * DAY), default=None
        )
    return lows

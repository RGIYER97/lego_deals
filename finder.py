"""Select current US discounts for the set cards without changing alert or grading rules."""

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from io import StringIO

from pydantic import TypeAdapter

from deals import D, Money, Settings, cents, clean
from tracker import (
    DAY,
    MIN_ALERT_DISCOUNT,
    MIN_ALERT_PIECES,
    Discount,
    comparable_prices,
    observations,
    price_source,
)

SORTS = (
    "Recommended",
    "Deal quality",
    "Purchase confidence",
    "Fan rating",
    "Below typical eBay price",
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
    allowance: Money = field(default_factory=D)
    min_gap: D | None = None
    delivered: bool = False
    thresholds: bool = False
    verified: bool = False
    trusted: bool = False
    screened: bool = False
    ebay_low: bool = False
    shipping_shown: bool = False
    watchlist: bool = False
    tracked_low: bool = False
    min_stars: D = field(default_factory=D)
    min_score: int = 0
    min_confidence: int = 0
    hide_owned: bool = True
    group_id: int | None = None
    sort: str = SORTS[0]


_search = TypeAdapter(Filters)


def read_filters(data):
    filters = _search.validate_json(data)
    return replace(filters, sort="Deal quality") if filters.sort == "True deal score" else filters


def set_default(db, filters):
    with db:
        db.execute(
            "INSERT OR REPLACE INTO finder_defaults VALUES(1,?)", (_search.dump_json(filters),)
        )


def default_filters(db):
    row = db.execute("SELECT filters FROM finder_defaults WHERE id=1").fetchone()
    return read_filters(row[0]) if row else Filters()


def saved_searches(db):
    return {
        name: read_filters(data)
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
    allowance: D = field(default_factory=D)
    owned: bool = False
    list_ids: frozenset[int] = field(default_factory=frozenset)

    def with_allowance(self, amount):
        """Return a separate view when a search simulates unknown charges."""
        extra = self.offer.extra_cost(amount)
        return self if extra == self.allowance else replace(self, allowance=extra)

    @property
    def display_cost(self):
        return self.price + self.allowance

    @property
    def display_savings(self):
        return self.saved - self.allowance

    @property
    def display_percent(self):
        return 100 * self.display_savings / self.item.msrp if self.allowance else self.percent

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
    for entry, other_price, other_store in comparable_prices(entries, now, cfg):
        item, offer, result, _, origin, seen = entry
        price = offer.known_cost
        saved = item.msrp - price
        yield Pick(
            item,
            offer,
            result,
            price,
            saved,
            100 * saved / item.msrp,
            origin,
            seen,
            other_price=other_price,
            other_store=other_store,
        )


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


def hidden_sets(db, quotes, now, *, persist=True):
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
    if not persist:
        return {n: state for n, state in hidden.items() if n not in expired}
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
    return f"{offer.condition}/{offer.shipping_basis}/{offer.fees is not None}"


@dataclass(frozen=True)
class Visit:
    stamp: int
    prices: dict[str, dict[str, dict[str, str]]]

    def previous(self, match):
        store = self.prices.get(match.item.number, {}).get(match.offer.market, {})
        prior = store.get(price_basis(match))
        return D(prior) if prior is not None else None

    def drop(self, match, *, percent=False):
        prior = self.previous(match)
        if prior is None or prior <= match.price:
            return D(0)
        amount = prior - match.price
        return 100 * amount / prior if percent else amount

    def change(self, match):
        stores = self.prices.get(match.item.number)
        if stores is None:
            return "New deal"
        store = stores.get(match.offer.market)
        if store is None:
            return "New store"
        if amount := self.drop(match):
            return f"Down ${amount:,.2f}"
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
    return m.item.pieces >= MIN_ALERT_PIECES and m.display_percent >= MIN_ALERT_DISCOUNT


def shortlist(quotes, cfg, filters=Filters(), watched=()):
    """Filter individual quotes, then choose a representative for each set and store."""
    terms = clean(filters.search).split()
    groups = defaultdict(list)
    for m in quotes:
        item, offer = m.item, m.offer
        if offer.market in cfg.stores.excluded:
            continue
        m = m.with_allowance(cfg.stores.allowance_for(offer.market, filters.allowance))
        if m.display_savings <= 0:
            continue
        if (
            (filters.hide_owned and m.owned)
            or (filters.group_id is not None and filters.group_id not in m.list_ids)
            or m.result.confidence_score < filters.min_confidence
            or (filters.stores and offer.market not in filters.stores)
            or (filters.themes and item.theme not in filters.themes)
            or (filters.watchlist and item.number not in watched)
            or (filters.budget is not None and m.display_cost > filters.budget)
            or item.pieces < filters.pieces
            or m.display_percent < filters.percent
            or m.display_savings < filters.savings
            or (filters.min_gap is not None and (m.gap is None or m.gap < filters.min_gap))
            or (filters.delivered and offer.total is None)
            or (filters.thresholds and m.display_cost > cfg.ceiling(item.msrp))
            or (filters.verified and not item.verified)
            or (filters.trusted and not m.result.reliable)
            or (filters.screened and offer.reported_positive_floor is None)
            or (filters.shipping_shown and offer.shipping is None and offer.us_shipping is None)
            or (filters.ebay_low and not m.result.at_ebay_low)
            or (item.stars or 0) < filters.min_stars
            or m.result.score < filters.min_score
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
            m.display_cost > cfg.ceiling(m.item.msrp),
            -m.result.score,
            -m.result.confidence_score,
            -m.display_percent,
            -m.display_savings,
        )

    order = {
        "Recommended": priority,
        "Deal quality": lambda m: -m.result.score,
        "Purchase confidence": lambda m: -m.result.confidence_score,
        "Fan rating": lambda m: -(m.item.stars or 0),
        "Below typical eBay price": lambda m: (
            -m.result.ebay_discount if m.result.ebay_discount is not None else D("Infinity")
        ),
        "Biggest discount": lambda m: -m.display_percent,
        "Most saved": lambda m: -m.display_savings,
        "Biggest store gap": lambda m: -m.gap if m.gap is not None else D("Infinity"),
        "Lowest price": lambda m: m.display_cost,
        "Newest check": lambda m: -m.seen,
        "Price per piece": lambda m: m.display_cost / m.item.pieces,
    }[sort]

    def rank(m):
        return (
            order(m),
            m.display_cost,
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
    new = []
    for group in groups:
        lead = next((m for m in group if visit.change(m).startswith("New")), None)
        if lead is not None:
            new.append([lead, *(m for m in group if m is not lead)])
    new.sort(key=lambda group: rank(group[0]))
    return new, rank_drops(groups, visit, rank)


def rank_drops(groups, visit, rank, *, minimum=0, order="Current sort"):
    """Select a leading price cut per set without dropping competing stores from Compare."""

    def key(m):
        if order == "Current sort":
            return rank(m)
        return (-visit.drop(m, percent=order == "Largest % drop"), rank(m))

    selected = []
    threshold = max(D(".01"), minimum)
    for group in groups:
        candidates = [m for m in group if visit.drop(m) >= threshold]
        if candidates:
            lead = min(candidates, key=key)
            selected.append([lead, *(m for m in group if m is not lead)])
    return sorted(selected, key=lambda group: key(group[0]))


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
            "Estimated extra USD",
            "Estimated total USD",
            "Estimated savings USD",
            "Estimated off percent",
            "Item USD",
            "Shipping USD",
            "Reported US shipping estimate USD",
            "Reported positive feedback floor percent",
            "eBay days tracked",
            "eBay prior low USD",
            "eBay median daily low USD",
            "Below eBay median percent",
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
            "Previous known cost USD",
            "Price drop USD",
            "Price drop percent",
            "Seller",
            "Positive percent",
            "Fan stars out of 5",
            "Fan sites",
            "Deal quality",
            "Purchase confidence",
            "Owned",
            "Seller reliability",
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
        drop = visit.drop(m) if visit else None
        row = [
            item.number,
            item.name,
            item.theme,
            item.pieces,
            o.market,
            o.condition,
            m.price,
            m.allowance or None,
            m.display_cost if m.allowance else None,
            m.display_savings if m.allowance else None,
            round(m.display_percent, 2) if m.allowance else None,
            o.price,
            o.shipping,
            o.us_shipping,
            o.reported_positive_floor,
            m.result.ebay_days or None,
            m.result.ebay_low,
            m.result.ebay_typical,
            round(m.result.ebay_discount, 2) if m.result.ebay_discount is not None else None,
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
            visit.previous(m) if visit else None,
            drop or None,
            round(visit.drop(m, percent=True), 2) if drop else None,
            o.seller,
            o.positive,
            item.stars,
            ", ".join(r.site for r in item.ratings),
            m.result.score,
            m.result.confidence_score,
            m.owned,
            m.result.reliability,
            o.feedback,
            m.result.grade,
            price_source(o, m.origin),
            datetime.fromtimestamp(m.seen, UTC).isoformat(),
            o.url,
        ]
        writer.writerow([safe_text(v) if isinstance(v, str) else v for v in row])
    return output.getvalue().encode("utf-8-sig")


def more_stores(group, quotes, cfg, filters):
    """Extra offers for explicit inspection only. Retain seller and checkout safeguards."""
    shown = {m.offer.market for m in group}
    selected = group[0]
    candidates = (
        q
        for q in quotes
        if q.item.number == selected.item.number
        and q.offer.market not in shown
        and q.offer.condition == selected.offer.condition
    )
    safety = Filters(
        allowance=filters.allowance,
        hide_owned=filters.hide_owned,
        delivered=filters.delivered,
        trusted=filters.trusted,
        screened=filters.screened,
        shipping_shown=filters.shipping_shown,
        min_confidence=filters.min_confidence,
        verified=filters.verified,
        sort="Lowest price",
    )
    alternatives = shortlist(candidates, cfg, safety)
    return alternatives[0] if alternatives else []


def previous_lows(db, group):
    """Compute before opening the dialog, while the dashboard connection is still open."""
    lows = {}
    for m in group:
        rows = observations(db, m.item.number, m.offer.condition, m.seen - 1, m.offer.total is None)
        lows[m.offer.market] = min(
            (price for seen, price in rows if seen >= m.seen - 30 * DAY), default=None
        )
    return lows


def personal_order(groups, suggestions, order):
    """Keep each store comparison together, interleaving interests for the mixed view."""
    if order == "Most similar":
        return sorted(
            groups, key=lambda g: (-suggestions[g[0].item.number].score, g[0].item.number)
        )
    if order != "Best mix":
        return groups

    def preference(group):
        m = group[0]
        fit = min(100, suggestions[m.item.number].score)
        return -(0.45 * fit + 0.35 * m.result.score + 0.20 * m.result.confidence_score)

    counts = Counter()
    rounds = defaultdict(list)
    for group in sorted(groups, key=preference):
        interest = suggestions[group[0].item.number].interest
        rounds[counts[interest]].append(group)
        counts[interest] += 1
    return [group for batch in rounds.values() for group in batch]

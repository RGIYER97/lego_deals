"""SQLite state, discovery, and local alerts shared by the UI and scheduled runner."""

import csv
import fcntl
import os
import sqlite3
import xml.etree.ElementTree as ET
from collections import defaultdict
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_FLOOR
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import time

import httpx
from dotenv import load_dotenv
from pydantic import TypeAdapter

import collection
import discovery
import ebay_history
import ratings
import sources
from deals import (
    GRADES,
    Benchmark,
    D,
    Offer,
    Result,
    Set,
    Settings,
    StorePreferences,
    evaluate,
    issues,
)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
HOME = Path(os.getenv("LEGO_DATA_DIR", ROOT / "data"))
HOUR = 3600
BRICKLINK_TTL = 6 * HOUR
DAY = 24 * HOUR
year_catalog = TypeAdapter(list[Set])
MIN_ALERT_PIECES = 201
MIN_ALERT_DISCOUNT = 30


def alert_ceiling(item, rules):
    # A match needs a real discount. Never round a fractional ceiling up by a cent.
    return min(
        item.msrp * (100 - rules.min_off) / 100, item.msrp - max(rules.savings, D(".01"))
    ).quantize(D(".01"), rounding=ROUND_FLOOR)


def connect(path=None):
    if path is None:
        HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = HOME / "deals.sqlite"
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    collection.setup(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS ebay_history(number TEXT PRIMARY KEY, checked INTEGER, points TEXT);
    CREATE TABLE IF NOT EXISTS fan_cache(provider TEXT, scope TEXT, checked INTEGER, payload TEXT,
      PRIMARY KEY(provider,scope));
    CREATE TABLE IF NOT EXISTS catalog(number TEXT PRIMARY KEY, doc TEXT, enriched INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS brickset_years(year INTEGER PRIMARY KEY, fetched INTEGER, sets BLOB);
    CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY, doc TEXT);
    CREATE TABLE IF NOT EXISTS watch(number TEXT PRIMARY KEY, target TEXT);
    CREATE TABLE IF NOT EXISTS item_watch(number TEXT PRIMARY KEY, target TEXT);
    CREATE TABLE IF NOT EXISTS target_hits(number TEXT, condition TEXT, basis TEXT, price TEXT, PRIMARY KEY(number,condition,basis));
    CREATE TABLE IF NOT EXISTS owl_quotes(
        key TEXT PRIMARY KEY, signature TEXT NOT NULL, quoted INTEGER NOT NULL,
        shipping TEXT NOT NULL, fees TEXT);
    CREATE TABLE IF NOT EXISTS offers(key TEXT PRIMARY KEY, number TEXT, origin TEXT, zip TEXT, seen INTEGER, doc TEXT);
    CREATE TABLE IF NOT EXISTS history(key TEXT, number TEXT, condition TEXT, seen INTEGER, price TEXT, PRIMARY KEY(key,seen));
    CREATE TABLE IF NOT EXISTS item_history(key TEXT, number TEXT, condition TEXT, seen INTEGER, price TEXT, PRIMARY KEY(key,seen));
    CREATE INDEX IF NOT EXISTS history_sets ON history(number,condition,seen);
    CREATE INDEX IF NOT EXISTS item_history_sets ON item_history(number,condition,seen);
    CREATE TABLE IF NOT EXISTS benchmarks(number TEXT, condition TEXT, seen INTEGER, doc TEXT, PRIMARY KEY(number,condition));
    CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY, number TEXT, condition TEXT, key TEXT, seller TEXT, total TEXT, seen INTEGER, summary TEXT, url TEXT);
    CREATE TABLE IF NOT EXISTS runs(source TEXT PRIMARY KEY, seen INTEGER, status TEXT);
    CREATE TABLE IF NOT EXISTS hidden_sets(number TEXT PRIMARY KEY, duration TEXT NOT NULL,
        stamp INTEGER NOT NULL, basis TEXT, price TEXT);
    CREATE TABLE IF NOT EXISTS saved_searches(name TEXT PRIMARY KEY COLLATE NOCASE, filters TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS finder_visit(id INTEGER PRIMARY KEY, visited INTEGER, prices TEXT);
    CREATE TABLE IF NOT EXISTS checked_sets(number TEXT PRIMARY KEY, seen INTEGER);
    """)
    if db.execute("PRAGMA user_version").fetchone()[0] < 1:
        with db:
            db.execute("""INSERT OR IGNORE INTO item_history
                SELECT key,number,'Sealed',seen,json_extract(doc,'$.price')
                FROM offers WHERE key LIKE 'Live:Brick Owl:%' AND json_extract(doc,'$.condition')='Sealed'""")
            db.execute("PRAGMA user_version=1")
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                db.execute("ALTER TABLE target_hits ADD COLUMN owl_item TEXT")
                db.execute("PRAGMA user_version=2")
    if not db.execute("SELECT 1 FROM catalog LIMIT 1").fetchone():
        with (ROOT / "catalog.csv").open() as f, db:
            for row in csv.DictReader(f):
                save_item(db, Set(**row))
    return db


def save_item(db, item, stamp=0):
    db.execute(
        "INSERT OR REPLACE INTO catalog VALUES (?,?,?)",
        (item.number, item.model_dump_json(), stamp),
    )


def catalog(db):
    result = {
        r["number"]: Set.model_validate_json(r["doc"])
        for r in db.execute("SELECT * FROM catalog ORDER BY number")
    }
    ratings.attach(db, result)
    return result


def release_years():
    year = datetime.now().year
    return range(year, year - 10, -1)


def brickset_year(db, client, year):
    cached = db.execute(
        "SELECT sets FROM brickset_years WHERE year=? AND fetched>=?",
        (year, int(time()) - 7 * DAY),
    ).fetchone()
    if cached:
        return year_catalog.validate_json(cached[0])
    items = list(sources.brickset(client, year))
    if items:
        with db:
            db.execute(
                "INSERT OR REPLACE INTO brickset_years VALUES (?,?,?)",
                (year, int(time()), year_catalog.dump_json(items)),
            )
    return items


def add_releases(db, releases):
    # Only fill missing ages on existing records, including manually verified prices.
    with db:
        before = db.total_changes
        db.executemany(
            "INSERT INTO catalog(number, doc) VALUES (?,?) ON CONFLICT(number) DO NOTHING",
            [(item.number, item.model_dump_json()) for item in releases],
        )
        added = db.total_changes - before
        db.executemany(
            """UPDATE catalog SET doc=json_set(doc, '$.min_age', ?)
               WHERE number=? AND json_extract(doc, '$.min_age') IS NULL""",
            [(item.min_age, item.number) for item in releases if item.min_age is not None],
        )
    return added


def settings(db):
    row = db.execute("SELECT doc FROM config WHERE id=1").fetchone()
    return Settings.model_validate_json(row[0]) if row else Settings()


def save_config(db, cfg):
    with db:
        db.execute("INSERT OR REPLACE INTO config VALUES(1,?)", (cfg.model_dump_json(),))


def watchlist(db):
    return {n: D(t) if t else None for n, t in db.execute("SELECT * FROM watch")}


def item_targets(db):
    return {n: D(t) for n, t in db.execute("SELECT * FROM item_watch")}


def save_watch(db, number, delivered, item_price):
    delivered = D(str(delivered)) if delivered else None
    item_price = D(str(item_price)) if item_price else None
    current = watchlist(db)
    if (
        number in current
        and current[number] == delivered
        and item_targets(db).get(number) == item_price
    ):
        return
    with db:
        db.execute(
            "INSERT OR REPLACE INTO watch VALUES(?,?)",
            (number, str(delivered) if delivered else None),
        )
        db.execute("DELETE FROM item_watch WHERE number=?", (number,))
        if item_price:
            db.execute("INSERT INTO item_watch VALUES(?,?)", (number, str(item_price)))
        db.execute("DELETE FROM target_hits WHERE number=? AND basis!='catalog'", (number,))


def remove_watch(db, number):
    with db:
        db.execute("DELETE FROM list_members WHERE number=?", (number,))
        db.execute("DELETE FROM watch WHERE number=?", (number,))
        db.execute("DELETE FROM item_watch WHERE number=?", (number,))
        db.execute("DELETE FROM target_hits WHERE number=? AND basis!='catalog'", (number,))


def key_for(o, origin):
    return f"{origin}:{o.market}:{o.id}"


def owl_signature(number, offer, zipcode):
    # A listing URL can cover several lots. Tie checkout costs to one exact purchase.
    identity = (
        number,
        offer.id,
        offer.seller,
        offer.url,
        offer.condition,
        f"{offer.price:.2f}",
        zipcode,
    )
    return sha256(repr(identity).encode()).hexdigest()


def save_owl_quote(db, number, offer, zipcode, stamp, shipping, fees=None):
    """Store a local checkout quote separately so scans can replace the raw listings."""
    key = key_for(offer, "Live")
    signature = owl_signature(number, offer, zipcode)
    with db:
        if shipping is None:
            db.execute("DELETE FROM owl_quotes WHERE key=? AND signature=?", (key, signature))
            return
        row = db.execute(
            "SELECT doc, seen FROM offers WHERE key=? AND number=? AND zip=? AND origin='Live'",
            (key, number, zipcode),
        ).fetchone()
        current = Offer.model_validate_json(row["doc"]) if row else None
        if (
            not zipcode
            or settings(db).zip_code != zipcode
            or current is None
            or current.market != "Brick Owl"
            or current.shipping is not None
            or not current.active
            or not current.fixed
            or not 0 <= stamp - row["seen"] <= lifetime(current, "Live")
            or owl_signature(number, current, zipcode) != signature
        ):
            raise ValueError(
                "Listing or destination changed. Refresh the set and recheck shipping."
            )
        validated = Offer.model_validate(
            {**current.model_dump(), "shipping": shipping, "fees": fees}
        )
        db.execute(
            "INSERT OR REPLACE INTO owl_quotes VALUES (?,?,?,?,?)",
            (
                key,
                signature,
                stamp,
                str(validated.shipping),
                str(validated.fees) if fees is not None else None,
            ),
        )


def record(db, number, o, origin, zipcode, stamp):
    key = key_for(o, origin)
    db.execute(
        "INSERT OR REPLACE INTO offers VALUES (?,?,?,?,?,?)",
        (key, number, origin, zipcode, stamp, o.model_dump_json()),
    )
    if not o.active or not o.fixed or o.condition == "Unknown":
        return
    item = Set.model_validate_json(
        db.execute("SELECT doc FROM catalog WHERE number=?", (number,)).fetchone()[0]
    )
    if issues(item, o.title, o.condition):
        return
    if (
        origin in discovery.PROVIDERS
        or (o.domestic and not o.concerns)
        or (origin == "Live" and o.market in ("Brick Owl", "Amazon"))
    ):
        db.execute(
            "INSERT OR REPLACE INTO item_history VALUES(?,?,?,?,?)",
            (key, number, o.condition, stamp, str(o.price)),
        )
    if o.total is not None and o.domestic and not o.concerns:
        db.execute(
            "INSERT OR REPLACE INTO history VALUES(?,?,?,?,?)",
            (key, number, o.condition, stamp, str(o.total)),
        )


def observations(db, number, condition, now, item_only):
    table = "item_history" if item_only else "history"
    rows = db.execute(
        f"""SELECT seen, MIN(CAST(price AS REAL)) FROM {table}
        WHERE number=? AND condition=? AND seen BETWEEN ? AND ? GROUP BY seen ORDER BY seen""",
        (number, condition, now - 180 * DAY, now),
    )
    return [(seen, D(str(price))) for seen, price in rows]


def price_windows(prices, now):
    for days in (30, 90, 180):
        values = [price for seen, price in prices if now - days * DAY <= seen <= now]
        yield {
            "Window": f"{days} days",
            "Checks": len(values),
            "Low": min(values) if values else None,
            "Average": sum(values) / len(values) if values else None,
            "Change": 100 * (values[-1] / values[0] - 1) if len(values) > 1 else None,
        }


def benchmark(db, number, condition, stamp):
    row = db.execute(
        "SELECT doc FROM benchmarks WHERE number=? AND condition=? AND seen>=?",
        (number, condition, stamp - BRICKLINK_TTL),
    ).fetchone()
    return Benchmark.model_validate_json(row[0]) if row and row[0] else None


def listings(db, cfg, stamp=None):
    if stamp is None:
        stamp = int(time())
    items = catalog(db)
    rates = defaultdict(list)
    for item in items.values():
        rates[item.theme].append(item.msrp / item.pieces)
    themes = {theme: median(values) for theme, values in rates.items() if len(values) >= 2}
    lows = {}
    owl_quotes = {
        row["key"]: row
        for row in db.execute(
            "SELECT * FROM owl_quotes WHERE quoted > ? AND quoted <= ?", (stamp - DAY, stamp)
        )
    }
    ebay_windows = ebay_history.windows(db, stamp)
    result = []
    for key, number, origin, zipcode, seen, doc in db.execute("SELECT * FROM offers"):
        item = items[number]
        o = Offer.model_validate_json(doc)
        if stamp - seen > lifetime(o, origin):
            o.concerns.append("Stale • recheck availability")
        if cfg.zip_code != zipcode or not zipcode:
            o.concerns.append("Recheck destination ZIP")
        quote = owl_quotes.get(key)
        if (
            quote
            and origin == "Live"
            and o.market == "Brick Owl"
            and o.shipping is None
            and zipcode
            and cfg.zip_code == zipcode
            and 0 <= stamp - seen <= lifetime(o, origin)
            and quote["signature"] == owl_signature(number, o, zipcode)
        ):
            o.shipping = D(quote["shipping"])
            if o.fees is None and quote["fees"] is not None:
                o.fees = D(quote["fees"])
            o.concerns.append(f"Your Brick Owl shipping quote from {when(quote['quoted'])}")
        b = benchmark(db, number, o.condition, stamp)
        basis = o.total is None
        lookup = (number, o.condition, seen, basis)
        if lookup not in lows:
            prices = observations(db, number, o.condition, seen - 1, basis)
            lows[lookup] = min((p for _, p in prices), default=None)
        r = evaluate(item, o, cfg, b, lows[lookup], themes.get(item.theme))
        if o.market == "eBay" and o.us_shipping is not None and number in ebay_windows:
            ebay_history.compare(r, o, ebay_windows[number])
        # The official sale feed verifies the storefront, but supplies no buyer feedback.
        if origin == "LEGO US Sale" and o.market == "LEGO" and r.reliability == "Unknown":
            r.reliability = "LEGO direct"
            r.evidence["Seller evidence"] = 20
        if (
            origin == "BrickDeals.us · Walmart"
            and o.market == "Walmart"
            and o.seller == "Walmart.com"
            and r.reliability == "Unknown"
        ):
            r.reliability = "Walmart reported"
        result.append((item, o, r, b, origin, seen))
    # Completed sales have priority. Asking prices can supply up to half the market points.
    for entry, alternative, store in comparable_prices(result, stamp, cfg):
        _, offer, score, *_ = entry
        if alternative is not None and score.points["Market comparison"] is None:
            gap = 1 - offer.known_cost / alternative
            score.points["Market comparison"] = round(10 * max(D(0), min(D(1), gap / D(".20"))))
            score.comparison_store = store
    result.sort(
        key=lambda x: (
            GRADES.index(x[2].grade) if x[2].grade in GRADES else 6,
            -(x[2].discount or 0),
            x[1].total or 0,
        )
    )
    return result


def lifetime(offer, origin):
    if origin == "BrickDiscounts" and offer.market == "eBay":
        return discovery.EBAY_MAX_AGE
    if origin in discovery.PROVIDERS:
        return discovery.MAX_AGE
    return DAY if origin == "Manual" or offer.market == "Amazon" else 5 * HOUR


def save_prices(db, item, data, links, zipcode, stamp):
    count = 0
    with db:
        for name, (price, shipping, fees) in data.items():
            if price is None:
                continue
            offer = Offer(
                id=manual_id(name, item.number),
                market=name,
                url=links[name],
                title=f"LEGO {item.variant} {item.name} sealed",
                condition="Sealed",
                price=price,
                shipping=shipping,
                fees=fees,
                domestic=True,
            )
            record(db, item.number, offer, "Manual", zipcode, stamp)
            count += 1
    return count


def current_quotes(entries, now):
    for entry in entries:
        item, offer, result, _, origin, seen = entry
        if offer.condition == "Unknown":
            continue
        if not offer.active or not offer.fixed or issues(item, offer.title, offer.condition):
            continue
        if now - seen > lifetime(offer, origin) or "Recheck destination ZIP" in result.reasons:
            continue
        yield entry


def comparable_prices(entries, now, cfg):
    """Pair each eligible discount with the cheapest like-for-like rival before filters."""
    groups = defaultdict(dict)
    eligible = []
    for entry in current_quotes(entries, now):
        item, offer, result, *_ = entry
        if (
            (offer.condition == "Complete used" and not cfg.used)
            or offer.protected is False
            or result.risky
            or not item.msrp * D(".30") < offer.known_cost < item.msrp
        ):
            continue
        key = (item.number, offer.condition, offer.shipping_basis, offer.fees is not None)
        stores = groups[key]
        # Keep all reported quotes in the visit snapshot so unmuting a store
        # does not manufacture new deals. Omit muted stores from rival prices.
        if offer.market not in cfg.stores.excluded:
            stores[offer.market] = min(offer.known_cost, stores.get(offer.market, offer.known_cost))
        eligible.append((entry, stores))
    for entry, stores in eligible:
        alternatives = (
            (price, market) for market, price in stores.items() if market != entry[1].market
        )
        price, store = min(alternatives, default=(None, ""))
        yield entry, price, store


def store_quotes(db, cfg, number, now):
    quotes = [
        entry
        for entry in current_quotes(listings(db, cfg, now), now)
        if entry[0].number == number and entry[1].condition in ("Sealed", "Unconfirmed new")
    ]
    return sorted(quotes, key=lambda e: (e[1].total or D("Infinity"), e[1].price))


@dataclass
class Discount:
    item: Set
    offer: Offer
    result: Result
    price: D
    saved: D
    percent: D
    origin: str
    seen: int

    @property
    def rank(self):
        return self.price, -self.result.score, -self.seen


def advertised_condition(offer, origin):
    if offer.market == "Amazon" and origin == "Live":
        return "Unconfirmed new"
    return offer.condition


def price_source(offer, origin):
    if origin.startswith("BrickDeals.us · "):
        return "BrickDeals.us"
    if origin == "BrickFact eBay":
        return "BrickFact"
    if origin == "Live":
        return "Brickset RSS" if offer.market == "Amazon" else offer.market
    if origin == "Manual" and offer.condition == "Unconfirmed new":
        return "r/legodeal (manual)"
    return origin


def save_reddit_report(db, items, title, url, zipcode, stamp):
    """Store a user-supplied post separately from the automated feed and alerts."""
    if not zipcode:
        return
    offer = discovery.community_offer("r/legodeal", items, title, url.strip())
    if offer:
        number = offer.id
        offer.id = manual_id("r/legodeal", offer.url)
        with db:
            record(db, number, offer, "Manual", zipcode, stamp)
        return number


def discounts(
    entries,
    numbers,
    now,
    *,
    delivered,
    use_known_cost=False,
    percent=0,
    budget=None,
    savings=0,
    markets=(),
    providers=(),
    conditions=(),
    free_shipping=False,
    qualified=False,
    min_score=0,
    pricing=None,
):
    """Filter offers before picking the cheapest matching quote per set."""
    best = {}
    for item, offer, result, _, origin, seen in current_quotes(entries, now):
        if item.number not in numbers or (markets and offer.market not in markets):
            continue
        if providers and price_source(offer, origin) not in providers:
            continue
        if conditions and advertised_condition(offer, origin) not in conditions:
            continue
        if free_shipping and offer.shipping != 0:
            continue
        if (qualified and not result.qualifies) or result.score < min_score:
            continue
        price = offer.total if delivered else (offer.known_cost if use_known_cost else offer.price)
        if pricing and offer.known_cost > pricing.ceiling(item.msrp):
            continue
        if price is None or price >= item.msrp or (budget is not None and price > budget):
            continue
        saved = item.msrp - price
        discount = 100 * saved / item.msrp
        if saved < savings or discount < percent:
            continue
        match = Discount(item, offer, result, price, saved, discount, origin, seen)
        if item.number not in best or match.rank < best[item.number].rank:
            best[item.number] = match
    return sorted(best.values(), key=lambda match: -match.percent)


@dataclass(frozen=True)
class AlertCheck:
    offer: Offer
    result: Result
    origin: str
    seen: int
    basis: str
    limit: D | None
    gap: D
    blockers: tuple[str, ...]
    price_conflict: str
    extra: D

    @property
    def estimated_cost(self):
        return self.offer.known_cost + self.extra

    @property
    def matches(self):
        return not self.blockers and self.gap == 0

    @property
    def priority(self):
        return (
            bool(self.blockers or self.price_conflict),
            self.gap,
            self.estimated_cost,
            self.offer.total is None,
            -self.result.score,
            -self.seen,
        )


def alert_checks(entries, watched, item_limits, stamp, rules, *, preview, stores=None):
    """Evaluate each applicable target. The watchlist can also explain non-price blockers."""
    stores = stores or StorePreferences()
    for item, offer, result, _, origin, seen in entries:
        if offer.market in stores.excluded:
            continue
        if origin != "Live" and origin not in discovery.PROVIDERS:
            continue
        if preview:
            if not stamp - lifetime(offer, origin) <= seen <= stamp:
                continue
        elif seen != stamp and not (
            (origin in discovery.PROVIDERS or offer.market == "Amazon")
            and stamp - lifetime(offer, origin) <= seen <= stamp
        ):
            continue
        if (
            not offer.active
            or not offer.fixed
            or offer.condition == "Unknown"
            or issues(item, offer.title, offer.condition)
            or "Condition outside preferences" in result.reasons
            or "Recheck destination ZIP" in result.reasons
            or result.risky
            or offer.protected is False
            or offer.known_cost <= item.msrp * D(".30")
        ):
            continue
        if (
            origin == "Live"
            and offer.market not in ("Brick Owl", "Amazon")
            and (offer.concerns or not offer.domestic)
        ):
            continue

        delivered = watched.get(item.number)
        item_limit = item_limits.get(item.number)
        price = offer.known_cost
        ceiling = alert_ceiling(item, rules)
        extra = stores.extra(offer, rules.allowance)
        blockers = []
        if item.pieces < rules.min_pieces:
            blockers.append(f"Needs {rules.min_pieces:,}+ pieces")
        if rules.watched_only and item.number not in watched:
            blockers.append("Watchlist only")
        if rules.delivered_only and offer.total is None:
            blockers.append("Delivery cost missing")
        if rules.reliable_only and not result.reliable:
            blockers.append("Seller minimums unconfirmed")
        if rules.ebay_low_only and not result.at_ebay_low:
            blockers.append(
                "Above prior eBay low" if result.ebay_days else "No comparable eBay history"
            )
        if rules.qualified_only and not result.qualifies:
            blockers.append("Outside Best deals")
        if result.confidence_score < rules.min_confidence:
            blockers.append(f"Purchase confidence below {rules.min_confidence}")
        if result.score < rules.min_score:
            blockers.append(f"Deal quality below {rules.min_score}")
        if (item.stars or 0) < rules.min_stars:
            blockers.append(
                f"Fan rating below {rules.min_stars:g}" if item.stars else "Fan rating missing"
            )
        # A saved item target can still match if the delivered price is unavailable.
        limits = []
        if delivered:
            limits.append(("delivered", delivered, price))
        if item_limit:
            limits.append(("item", item_limit, offer.price))
        if not limits:
            limits.append(("catalog", None, price))
        for basis, limit, target_price in limits:
            reasons = list(blockers)
            if basis == "delivered" and offer.total is None and not rules.delivered_only:
                reasons.append("Delivery cost missing")
            gap = max(
                stores.required_drop(offer, rules.allowance, ceiling),
                target_price - limit if limit is not None else D(0),
            )
            conflict = ""
            if price - gap <= item.msrp * D(".30"):
                conflict = "Target conflicts with the 70% discount exclusion"
            elif gap >= offer.price:
                conflict = "Known charges leave no room for the item price"
            yield (
                item,
                AlertCheck(
                    offer, result, origin, seen, basis, limit, gap, tuple(reasons), conflict, extra
                ),
            )


def best_target_prices(entries, watched, item_limits, stamp, rules, *, preview=False, stores=None):
    best = {}
    held = set()
    for item, check in alert_checks(
        entries, watched, item_limits, stamp, rules, preview=preview, stores=stores
    ):
        # A price miss rearms alerts. Missing information must not rearm them.
        if check.blockers:
            continue
        offer = check.offer
        condition = "Sealed" if offer.condition == "Unconfirmed new" else offer.condition
        key = (item.number, condition, check.basis)
        # A hypothetical charge alone cannot rearm an already sent alert.
        if (
            not check.matches
            and check.extra
            and offer.known_cost <= alert_ceiling(item, rules)
            and (check.limit is None or offer.price <= check.limit)
        ):
            held.add(key)
            continue
        rank = (not check.matches, check.estimated_cost, offer.total is None, -check.result.score)
        if key not in best or rank < best[key][0]:
            best[key] = rank, check.limit, item, offer, check.result, check.origin
    return {key: row for key, row in best.items() if not (key in held and row[0][0])}


def watch_progress(entries, watched, item_limits, stamp, rules, *, stores=None):
    """Prefer a match, then the smallest required price drop, then a blocked quote."""
    best = {}
    relevant = (entry for entry in entries if entry[0].number in watched)
    for item, check in alert_checks(
        relevant, watched, item_limits, stamp, rules, preview=True, stores=stores
    ):
        if item.number not in best or check.priority < best[item.number].priority:
            best[item.number] = check
    return best


def personal_blockers(db, rules):
    owned = collection.owned(db) if rules.skip_owned else {}
    selected = collection.members(db, rules.group_id) if rules.group_id else None
    suggested = (
        {s.number for s in collection.suggestions(db, catalog(db))}
        if rules.recommended_only
        else None
    )

    def blockers(number):
        reasons = []
        if number in owned:
            reasons.append("Owned · alerts skipped")
        if selected is not None and number not in selected:
            reasons.append("Outside your alert watchlist")
        if suggested is not None and number not in suggested:
            reasons.append("Outside your recommendations")
        return tuple(reasons)

    return blockers


def alert_scope(db, entries, rules):
    blockers = personal_blockers(db, rules)
    return [entry for entry in entries if not blockers(entry[0].number)]


def alert_preview(db, cfg, stamp):
    """Preview matching cached listings without rearming or recording any alert."""
    matches = best_target_prices(
        alert_scope(db, listings(db, cfg, stamp), cfg.alerts),
        watchlist(db),
        item_targets(db),
        stamp,
        cfg.alerts,
        preview=True,
        stores=cfg.stores,
    )
    unique = {}
    for rank, _, item, offer, result, origin in matches.values():
        if not rank[0]:
            unique[key_for(offer, origin)] = item, offer, result
    return sorted(
        unique.values(),
        key=lambda row: row[1].known_cost + cfg.stores.extra(row[1], cfg.alerts.allowance),
    )


def notify(db, entries, watched, stamp):
    messages = []
    cfg = settings(db)
    rules = cfg.alerts
    best = best_target_prices(
        alert_scope(db, entries, rules), watched, item_targets(db), stamp, rules, stores=cfg.stores
    )
    alerted = set()
    for key, (rank, limit, item, offer, result, origin) in best.items():
        # Repeat notifications always compare reported costs, never simulated changes.
        missed = rank[0]
        price = offer.known_cost
        lookup = "number=? AND condition=? AND basis=?"
        if missed:
            db.execute("DELETE FROM target_hits WHERE " + lookup, key)
            continue
        prior = db.execute(
            "SELECT price, owl_item FROM target_hits WHERE " + lookup, key
        ).fetchone()
        last = D(prior["price"]) if prior else None
        # When a checkout quote expires, compare item prices so disappearing
        # charges alone cannot generate a price-drop alert.
        if prior and prior["owl_item"] and offer.market == "Brick Owl" and offer.shipping is None:
            last = D(prior["owl_item"])
        seller = offer.market + ":" + offer.seller
        trigger = "Target reached" if limit else "Discount match"
        if last:
            trigger = f"Down ${last - price:.2f} since last alert"
        if last and price > last * (100 - rules.repeat_drop) / 100:
            if not rules.seller_changes or key[2] != "catalog" or price >= last:
                continue
            previous = db.execute(
                "SELECT seller FROM notices WHERE number=? AND condition=? ORDER BY id DESC LIMIT 1",
                (item.number, key[1]),
            ).fetchone()
            if not previous or previous[0] == seller:
                continue
            trigger = "Lower price from another seller"
        owl_item = (
            str(offer.price) if offer.market == "Brick Owl" and offer.shipping is not None else None
        )
        save_hit = "INSERT OR REPLACE INTO target_hits(number,condition,basis,price,owl_item) VALUES(?,?,?,?,?)"
        db.execute(save_hit, (*key, str(price), owl_item))
        # Removing a watch must not repeat a price already reported for that set.
        if limit:
            db.execute(
                save_hit,
                (item.number, key[1], "catalog", str(price), owl_item),
            )
        listing_key = key_for(offer, origin)
        if listing_key in alerted:
            continue
        alerted.add(listing_key)
        basis = "item before shipping and fees" if offer.total is None else "delivered"
        if origin in discovery.PROVIDERS:
            basis = "reported price · confirm checkout total"
        reference = "MSRP" if item.verified else "catalog retail · verify MSRP"
        percent = 100 * (item.msrp - price) / item.msrp
        if offer.total is None and price != offer.price:
            basis = "known cost · confirm remaining charges"
        if offer.us_shipping is not None:
            basis = f"including ${offer.us_shipping:.2f} estimated US shipping · confirm fees"
        summary = (
            f"{trigger} · {item.number} {item.name} · {item.pieces:,} pieces · {percent:.1f}% off · "
            f"${price:.2f} {basis} · ${item.msrp:.2f} {reference} · {offer.market} · "
            f"{advertised_condition(offer, origin)}"
        )
        if extra := cfg.stores.extra(offer, rules.allowance):
            estimated = price + extra
            summary += f" · Est. ${estimated:.2f} with ${extra:.2f} extra ({100 * (1 - estimated / item.msrp):.1f}% off)"
        if origin in discovery.PROVIDERS:
            summary += f" via {origin}"
        if limit:
            summary += f" · {key[2]} target ${limit:.2f}"
        summary += f" · Quality {result.score}/100 · Confidence {result.confidence_score}/100 · Seller {result.reliability}"
        if result.at_ebay_low:
            summary += f" · At or below prior eBay low (${result.ebay_low:.2f} over {result.ebay_days} days tracked)"
        if item.stars:
            summary += f" · ★ {item.stars}/5"
        if result.reasons:
            summary += " · verify at checkout"
        db.execute(
            "INSERT INTO notices(number,condition,key,seller,total,seen,summary,url) VALUES(?,?,?,?,?,?,?,?)",
            (
                item.number,
                key[1],
                listing_key,
                seller,
                str(offer.total) if offer.total is not None else None,
                stamp,
                summary,
                offer.url,
            ),
        )
        messages.append(summary)
    return messages


def status(db, source, value):
    db.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?)", (source, int(time()), value))


def clear_live(db, market, only):
    sql = "DELETE FROM offers WHERE origin='Live' AND key LIKE ?"
    pattern = f"Live:{market}:%"
    if only is None:
        db.execute(sql, (pattern,))
    else:
        db.executemany(sql + " AND number=?", [(pattern, n) for n in only])


def scope_label(only):
    if not only:
        return ""
    return f"Set {only[0]} · " if len(only) == 1 else f"{len(only)} sets · "


def refresh_amazon(db, client, items, zipcode, stamp, only=None):
    try:
        discounts = sources.amazon_discounts(client, {i.number: i for i in items}, stamp)
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, ArithmeticError) as exc:
        with db:
            clear_live(db, "Amazon", only)
            status(db, "Amazon via Brickset", "Failed · " + sources.message(exc))
        return
    with db:
        clear_live(db, "Amazon", only)
        for number, (published, offer) in discounts.items():
            record(db, number, offer, "Live", zipcode, published)
        scope = scope_label(only)
        status(db, "Amazon via Brickset", f"{scope}{len(discounts)} matching discounts · past 24h")


def refresh_reports(db, client, items, watched_items, zipcode, stamp, only=None, *, provider=None):
    catalog_scope = {item.number: item for item in items}
    refreshed = set()
    for name, fetch in discovery.PROVIDERS.items():
        if provider and name != provider:
            continue
        if not sources.ready(name):
            with db:
                status(db, name, "Credentials needed")
            continue
        scope = catalog_scope
        if name == "BrickPicker":
            # The API bills by set. Reserve automatic lookups for watched sets.
            selected = items if only and len(only) == 1 else watched_items[:10]
            scope = {item.number: item for item in selected if item.number.isdecimal()}
            if not scope:
                with db:
                    status(db, name, "Watch a set or refresh a single set to check Walmart")
                continue
        quotes = {}
        try:
            for seen, offer in fetch(client, scope, stamp):
                if offer.id not in scope or not stamp - lifetime(offer, name) < seen <= stamp:
                    continue
                key = (offer.market, offer.id)
                if key not in quotes or seen > quotes[key][0]:
                    quotes[key] = seen, offer
        except discovery.StoreFeedError as exc:
            with db:
                status(db, name, f"Failed · {exc}")
            continue
        except (
            httpx.HTTPError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            ArithmeticError,
            ET.ParseError,
            OverflowError,
        ) as exc:
            with db:
                status(db, name, "Failed · " + sources.message(exc))
            continue
        if name == "BrickDiscounts":
            watched = {item.number for item in watched_items}
            with_shipping = [o for _, o in quotes.values() if o.us_shipping is not None]
            with_shipping.sort(key=lambda o: (o.id not in watched, o.known_cost / scope[o.id].msrp))
            if with_shipping:
                info = ebay_history.refresh(db, client, [o.id for o in with_shipping], stamp)
                with db:
                    status(db, "eBay price history", info)
        with db:
            if only or name == "BrickPicker":
                db.executemany(
                    "DELETE FROM offers WHERE origin=? AND number=?", [(name, n) for n in scope]
                )
            else:
                db.execute("DELETE FROM offers WHERE origin=?", (name,))
            for seen, offer in quotes.values():
                record(db, offer.id, offer, name, zipcode, seen)
                refreshed.add(key_for(offer, name))
            status(db, name, scope_label(only) + f"{len(quotes)} reported prices")
    return refreshed


def refresh_brickdiscounts(db):
    return _public_refresh(db, ["BrickDiscounts"])


def failed_stores(db):
    return [
        name
        for (name,) in db.execute(
            "SELECT source FROM runs WHERE source LIKE 'BrickDeals.us · %' AND status LIKE 'Failed%' ORDER BY source"
        )
        if name in discovery.PROVIDERS
    ]


def retry_store_reports(db):
    names = failed_stores(db)
    if not names:
        return "No failed store reports."
    return _public_refresh(db, names)


def _public_refresh(db, names):
    """Update public US reports without sending desktop alerts or querying other marketplaces."""
    cfg = settings(db)
    if not cfg.zip_code:
        return "Set your ZIP in Settings first."
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (HOME / "refresh.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "Another refresh is already running."
        watched = watchlist(db)
        items = [
            item
            for item in catalog(db).values()
            if item.number in watched or not cfg.themes or item.theme in cfg.themes
        ]
        if not items:
            return "No sets match your selected themes."
        with httpx.Client(
            timeout=15, headers={"User-Agent": "PersonalLEGODealFinder/1.0"}
        ) as client:
            results = []
            watched_items = [item for item in items if item.number in watched]
            for name in names:
                refresh_reports(
                    db, client, items, watched_items, cfg.zip_code, int(time()), provider=name
                )
                info = db.execute("SELECT status FROM runs WHERE source=?", (name,)).fetchone()[0]
                results.append(
                    info
                    if name == "BrickDiscounts"
                    else name.removeprefix("BrickDeals.us · ") + " · " + info
                )
        return " | ".join(results)


def sync(db, only=None):
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (HOME / "refresh.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return []
        return refresh(db, only)


def refresh(db, only=None):
    cfg = settings(db)
    if not cfg.zip_code:
        return []
    stamp = int(time())
    watched = watchlist(db)
    sets = catalog(db)
    if isinstance(only, str):
        only = [only]
    items = (
        [sets[n] for n in only]
        if only is not None
        else [
            s
            for s in sets.values()
            if s.number in watched or not cfg.themes or s.theme in cfg.themes
        ]
    )
    if not items:
        return []
    # Rotate through the catalog while prioritizing the watchlist.
    day = stamp // DAY
    batch = stamp // (4 * HOUR)

    def rotate(group, n):
        if not group:
            return []
        start = (batch * n) % len(group)
        return (group[start:] + group[:start])[:n]

    watched_items = [s for s in items if s.number in watched]
    watches = rotate(watched_items, 25)
    other = [s for s in items if s.number not in watched]
    selected = watches + rotate(other, 40)
    notices = []
    with ExitStack() as stack:
        client = stack.enter_context(
            httpx.Client(timeout=15, headers={"User-Agent": "PersonalLEGODealFinder/1.0"})
        )
        if sources.ready("Brickset"):
            refresh_amazon(db, client, items, cfg.zip_code, stamp, only)
        refreshed = refresh_reports(
            db, client, items, rotate(watched_items, 10), cfg.zip_code, stamp, only
        )
        for source in ["BrickEconomy", "BrickLink", "eBay", "Brick Owl"]:
            if source == "eBay" and sources.ebay_sandbox():
                with db:
                    status(db, source, "Sandbox keys · live search disabled")
                continue
            if not sources.ready(source):
                with db:
                    status(db, source, "Credentials needed")
                continue
            try:
                offers = {}
                done = 0
                note = ""
                if source == "BrickEconomy":
                    used = db.execute(
                        "SELECT COUNT(*) FROM catalog WHERE enriched>=?", (day * DAY,)
                    ).fetchone()[0]
                    for item in selected:
                        if used >= 90 or done >= 15:
                            break
                        if (
                            db.execute(
                                "SELECT enriched FROM catalog WHERE number=?", (item.number,)
                            ).fetchone()[0]
                            > stamp - 7 * DAY
                        ):
                            continue
                        enriched = sources.economy(client, item)
                        with db:
                            save_item(db, enriched, stamp)
                        done += 1
                        used += 1
                    updated = catalog(db)
                    items = [updated[i.number] for i in items]
                elif source == "BrickLink":
                    bl = stack.enter_context(sources.bricklink_client())
                    for item in selected:
                        for cond in ["Sealed", "Complete used"] if cfg.used else ["Sealed"]:
                            if db.execute(
                                "SELECT 1 FROM benchmarks WHERE number=? AND condition=? AND seen>?",
                                (item.number, cond, stamp - BRICKLINK_TTL),
                            ).fetchone():
                                continue
                            b = sources.sold(bl, item, cond)
                            with db:
                                db.execute(
                                    "INSERT OR REPLACE INTO benchmarks VALUES(?,?,?,?)",
                                    (item.number, cond, stamp, b.model_dump_json() if b else None),
                                )
                            done += 1
                elif source == "eBay":
                    api = sources.Ebay(client, cfg.zip_code)
                    item_limits = item_targets(db)
                    targets = {
                        n: max(goal or 0, item_limits.get(n, 0)) for n, goal in watched.items()
                    }
                    for item in items:
                        if item.pieces >= cfg.alerts.min_pieces:
                            targets[item.number] = max(
                                alert_ceiling(item, cfg.alerts), targets.get(item.number, 0)
                            )
                    # Search recent listings, then probe watched sets and rotating catalog sets by price.
                    queries = [("LEGO sealed" if not cfg.used else "LEGO", items, "newlyListed")]
                    if only:
                        queries = []
                        for item in items:
                            targets[item.number] = max(item.msrp, targets.get(item.number, 0))
                    queries.extend(
                        (f"LEGO {s.code}", [s], "price")
                        for s in (items if only else watches + rotate(other, 10))
                    )
                    for q, scope, sort in queries:
                        for n, o in api.search(scope, cfg, q, sort, targets):
                            if o.id not in offers or len(o.concerns) < len(
                                offers[o.id][1].concerns
                            ):
                                offers[o.id] = (n, o)
                    if api.review_error:
                        note = " • comments unavailable: " + api.review_error
                else:
                    for item in selected:
                        for o in sources.owl(client, item):
                            offers[o.id] = (item.number, o)
                if source in ("eBay", "Brick Owl"):
                    with db:
                        clear_live(db, source, only)
                        for n, o in offers.values():
                            record(db, n, o, "Live", cfg.zip_code, stamp)
                        checked = selected if source == "Brick Owl" else watches + rotate(other, 10)
                        db.executemany(
                            "INSERT OR REPLACE INTO checked_sets VALUES(?,?)",
                            [(s.number, stamp) for s in checked],
                        )
                    done = len(offers)
                with db:
                    status(
                        db,
                        source,
                        scope_label(only)
                        + f"{done} {'listings' if source in ('eBay', 'Brick Owl') else 'updates'}"
                        + note,
                    )
            except (
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                ArithmeticError,
                httpx.HTTPError,
            ) as exc:
                with db:
                    if source in ("eBay", "Brick Owl"):
                        clear_live(db, source, only)
                    status(db, source, "Failed • " + sources.message(exc))
        if not only and (sources.ready("Brickset") or sources.ready("Brick Insights")):
            quoted = {r[0] for r in db.execute("SELECT DISTINCT number FROM offers")}
            priority = sorted(
                items, key=lambda i: (i.number not in watched, i.number not in quoted, -i.year)
            )
            results = ratings.refresh(db, client, priority, stamp)
            with db:
                for provider, info in results.items():
                    status(db, provider + " ratings", info)
    with db:
        db.execute("DELETE FROM history WHERE seen<?", (stamp - 180 * DAY,))
        db.execute("DELETE FROM item_history WHERE seen<?", (stamp - 180 * DAY,))
        db.execute("DELETE FROM owl_quotes WHERE quoted<=?", (stamp - DAY,))
        db.execute("DELETE FROM offers WHERE seen<?", (stamp - 7 * DAY,))
        # A provider outage can leave recent prices visible, but must not issue new alerts.
        entries = [
            entry
            for entry in listings(db, cfg, stamp)
            if (not only or entry[0].number in only)
            and (entry[4] not in discovery.PROVIDERS or key_for(entry[1], entry[4]) in refreshed)
        ]
        notices = notify(db, entries, watchlist(db), stamp)
    return notices


def manual_id(market, url):
    return sha256((market + url).encode()).hexdigest()[:22]


def when(stamp):
    return datetime.fromtimestamp(stamp, UTC).astimezone().strftime("%b %d, %H:%M")


if __name__ == "__main__":
    with closing(connect()) as db:
        for msg in sync(db):
            print(msg)
        for src, t, info in db.execute("SELECT * FROM runs"):
            print(when(t), src, info)

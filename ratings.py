"""Local fan scores, cached separately from the user's catalog and pricing data."""

from collections import defaultdict
from urllib.parse import urlsplit

import httpx
from pydantic import TypeAdapter

import sources
from deals import D, FanRating

WEEK = 604800
CACHE = TypeAdapter(dict[str, list[FanRating]])
SITES = {
    "brickset.com": "Brickset",
    "truenorthbricks.com": "True North Bricks",
    "brickarchitect.com": "Brick Architect",
    "brickfanatics.com": "Brick Fanatics",
    "thebrickfan.com": "The Brick Fan",
    "brothers-brick.com": "The Brothers Brick",
    "newelementary.com": "New Elementary",
    "rebrickable.com": "Rebrickable",
    "bricknerd.com": "BrickNerd",
}


def attach(db, items):
    variants = {item.variant: item for item in items.values()}
    scores = defaultdict(dict)
    for (data,) in db.execute("SELECT payload FROM fan_cache ORDER BY provider"):
        for variant, rows in CACHE.validate_json(data).items():
            if variant in variants:
                for row in rows:
                    # Brickset's own API supersedes syndicated copies of its ratings.
                    scores[variant][row.site] = row
    for variant, sites in scores.items():
        variants[variant].ratings = list(sites.values())


def brickset(client, year, stamp):
    result = {}
    seen = 0
    for row in sources.brickset_rows(client, year, extended=False):
        if int(row["year"]) != year:
            raise ValueError("Unexpected release year")
        seen += 1
        variant = f"{row['number']}-{int(row.get('numberVariant', 1))}"
        count = int(row.get("ratingCount") or 0)
        value = D(str(row.get("rating") or 0))
        if count > 0 and 0 < value <= 5:
            result[variant] = [
                FanRating(
                    site="Brickset",
                    stars=value,
                    votes=count,
                    checked=stamp,
                    url=f"https://brickset.com/sets/{variant}",
                )
            ]
    if not seen:
        raise ValueError("Empty catalog year")
    return result


def insights(client, variant, stamp):
    response = client.get(f"https://brickinsights.com/api/sets/{variant}", timeout=8)
    if response.status_code == 404:
        return {}
    data = sources.unpack(response)
    if data["set_id"] != variant:
        raise ValueError("Wrong set variant")
    seen = set()
    scores = defaultdict(list)
    for review in data["reviews"]:
        link = review.get("review_url") or ""
        parsed = urlsplit(link)
        site = SITES.get((parsed.hostname or "").removeprefix("www."))
        if not site or parsed.scheme not in ("http", "https") or link in seen:
            continue
        value = D(str(review.get("rating_converted") or 0))
        if not 0 < value <= 100:
            continue
        seen.add(link)
        scores[site].append(value / 20)
    # Aggregate by site. Ignore retailer reviews and unscored recommendations.
    return {
        variant: [
            FanRating(
                site=site,
                stars=sum(values) / len(values),
                checked=stamp,
                url=f"https://brickinsights.com/sets/{variant}",
            )
            for site, values in scores.items()
        ]
    }


def refresh(db, client, items, stamp, *, year_limit=1, review_limit=4):
    """Limit routine refreshes, including negative lookups. Keep good data on network errors."""
    items = list(items)
    prior = {
        (provider, scope): checked
        for provider, scope, checked in db.execute("SELECT provider,scope,checked FROM fan_cache")
    }
    years = sorted({item.year for item in items}, reverse=True)
    variants = list(dict.fromkeys(i.variant for i in items))
    results = {}
    for provider, scopes, fetch, limit, ttl in [
        ("Brickset", years, brickset, year_limit, WEEK),
        ("Brick Insights", variants, insights, review_limit, 4 * WEEK),
    ]:
        if not sources.ready(provider) or not limit:
            continue
        pending = [s for s in scopes if prior.get((provider, str(s)), -ttl) <= stamp - ttl]
        pending.sort(key=lambda s: prior.get((provider, str(s)), 0))
        done = 0
        for index, scope in enumerate(pending[:limit], 1):
            try:
                values = fetch(client, scope, stamp)
            except (
                httpx.HTTPError,
                ValueError,
                TypeError,
                KeyError,
                ArithmeticError,
                AttributeError,
                OverflowError,
            ) as exc:
                results[provider] = f"{done} updated · {sources.message(exc)}"
                break
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO fan_cache VALUES(?,?,?,?)",
                    (provider, str(scope), stamp, CACHE.dump_json(values)),
                )
            done = index
        else:
            results[provider] = f"{done} updated · {len(pending) - done} pending"
    return results

import json
from contextlib import closing
from datetime import UTC, datetime

import httpx
import pytest

import discovery as d
import sources
import tracker as t

NOW = int(datetime(2026, 12, 28, 17, 15, tzinfo=UTC).timestamp())
UPDATED = '<span class="last-updated-time">Last updated on 12/28/2026 9:00 AM PT</span>'
REFERRAL = "https://mavely.app.link/a234BC"
TARGET = "BrickDeals.us · Target"


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as db:
        t.save_config(db, t.Settings(zip_code="10001"))
        yield db


def fetch(db, provider, page, stamp=NOW):
    assert sources.ready(provider)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    with httpx.Client(transport=transport) as client:
        return list(d.PROVIDERS[provider](client, t.catalog(db), stamp))


def test_official_sale_requires_matching_us_sku_stock_and_price(db):
    url = "https://www.lego.com/en-us/product/rivendell-10316"
    offer = {
        "url": url,
        "priceCurrency": "USD",
        "price": "329.99",
        "availability": "https://schema.org/InStock",
    }
    product = {"@type": "Product", "sku": "10316", "url": url, "offers": offer}
    products = [
        product,
        dict(product, sku="10297"),
        dict(product, url=url.replace("en-us", "en-gb")),
    ]
    for changes in [
        {"availability": "https://schema.org/BackOrder"},
        {"priceCurrency": "CAD"},
        {"url": url + "0"},
        {"price": 0},
        {"price": 599.99},
        {"price": "NaN"},
    ]:
        products.append(dict(product, offers={**offer, **changes}))
    data = {
        "@type": "ItemList",
        "mainEntityOfPage": d.LEGO_SALE,
        "itemListElement": [{"item": p} for p in products],
    }
    page = f'<script type="application/ld+json">{json.dumps(data)}</script>'
    ((seen, quote),) = fetch(db, "LEGO US Sale", page)
    assert seen == NOW and quote.url == url and quote.price == t.D("329.99")
    assert quote.market == "LEGO" and quote.total is None
    with pytest.raises(ValueError):
        fetch(db, "LEGO US Sale", page.replace("en-us", "en-gb"))


def card(store="Target", sku="10316", url=REFERRAL, price="$329.99"):
    return f"""<div class="description"><span class="legoSetNumber">10316</span>
    <a class="productLink" data-id="{sku}" data-marketplace="{store}" href="{url}">
    <div class="titleBar"><b class="price">{price}</b><span class="title">Rivendell 10316</span></div>
    </a></div>"""


@pytest.mark.parametrize(
    "store,sku,href,market,expected",
    [
        (
            "Amazon",
            "B0DRW7PFQV",
            "https://www.amazon.com/dp/B0DRW7PFQV?tag=example",
            "Amazon",
            "https://www.amazon.com/dp/B0DRW7PFQV",
        ),
        ("Walmart", "18658671519", REFERRAL, "Walmart", "https://www.walmart.com/ip/18658671519"),
        ("Target", "10316", REFERRAL, "Target", REFERRAL),
        ("Macys", "10316", REFERRAL, "Macy's", REFERRAL),
        ("Scheels", "10316", REFERRAL, "Scheels", REFERRAL),
        (
            "FleetFarm",
            "10316",
            "https://www.fleetfarm.com/detail/lego/0000101856880",
            "Fleet Farm",
            None,
        ),
        (
            "HobbyTown",
            "10316",
            "https://www.hobbytown.com/lego-rivendell-leg10316/p1787990",
            "HobbyTown",
            None,
        ),
    ],
)
def test_store_update_and_links(db, store, sku, href, market, expected):
    origin = f"BrickDeals.us · {market}"
    ((seen, offer),) = fetch(db, origin, UPDATED + card(store, sku, href))
    assert seen == NOW - 900
    assert offer.market == market and offer.url == (expected or href)
    assert offer.condition == "Unconfirmed new" and offer.total is None
    assert t.price_source(offer, origin) == "BrickDeals.us"


def test_invalid_and_secondary_prices_skipped(db):
    cards = [
        card(),
        card("Walmart"),
        card(sku="10297"),
        card().replace("Rivendell 10316", "Rivendell 10297"),
        card(price="$0"),
        card(price="$600"),
        card(price="C$300"),
        card(price="$300 $310"),
        card(url=REFERRAL.replace("app.link", "app.link.example")),
        card().replace("Rivendell", "Sold out"),
        card().replace("<a ", "<div><a ").replace("</a>", "</a></div>"),
    ]
    assert len(fetch(db, TARGET, UPDATED + "".join(cards))) == 1
    with pytest.raises(ValueError):
        fetch(db, TARGET, UPDATED + card(), NOW - 900 + d.MAX_AGE)
    with pytest.raises(ValueError):
        fetch(db, TARGET, UPDATED + card(), NOW - 901)
    with pytest.raises(ValueError):
        fetch(db, TARGET, UPDATED + card("Walmart"))


def test_failed_store_does_not_block_target_or_ebay(db, monkeypatch):
    names = ["BrickDeals.us · Amazon", TARGET, "BrickFact eBay"]
    monkeypatch.setattr(d, "PROVIDERS", {k: d.PROVIDERS[k] for k in names})

    def respond(request):
        if request.url.params.get("marketplace") == "amazon":
            return httpx.Response(503)
        if request.url.params.get("marketplace") == "target":
            return httpx.Response(200, text=UPDATED + card())
        assert request.url.path == "/retailer/ebay-93"
        data = {
            "route": {"locale": "en-us", "path": request.url.path},
            "state": {
                "sets": {
                    "list": [{"id": 10316, "bestDeal": {"currency": "usd", "retailerPrice": 309}}]
                }
            },
        }
        return httpx.Response(
            200,
            text=f'<script id="brickfact-public-data">{json.dumps(data)}</script><a href="/sets/lego-rivendell-10316"></a>',
        )

    items = t.catalog(db)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        for stamp in [NOW, NOW + 60]:
            t.refresh_reports(db, client, items.values(), [], "10001", stamp)
    entries = t.listings(db, t.settings(db), NOW + 60)
    assert len(entries) == 2
    for market, source in [("eBay", "BrickFact"), ("Target", "BrickDeals.us")]:
        filters = {"markets": [market], "providers": [source]}
        assert t.discounts(entries, items, NOW + 60, delivered=False, **filters)
        assert not t.discounts(entries, items, NOW + 60, delivered=True, **filters)
        assert not t.discounts(entries, items, NOW + 60, delivered=False, qualified=True, **filters)
    assert (
        db.execute("SELECT count(*) FROM item_history WHERE seen=?", (NOW - 900,)).fetchone()[0]
        == 1
    )

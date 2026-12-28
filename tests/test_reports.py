import json
from contextlib import closing
from email.utils import formatdate

import httpx
import pytest

import discovery as d
import sources
import tracker as t

NOW = 1800000000
ZIP = "10001"
POST = "https://www.reddit.com/r/legodeal/comments/abc123/rivendell/"


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as conn:
        t.save_config(conn, t.Settings(zip_code=ZIP))
        yield conn


def test_brickfact_checks_store_currency_and_link(db):
    def reply(request):
        rows = [
            {"id": n, "bestDeal": {"currency": currency, "retailerPrice": 300.99}}
            for n, currency in [(10316, "usd"), (10318, "eur"), (10297, "usd")]
        ]
        state = {
            "route": {"locale": "en-us", "path": request.url.path},
            "state": {"sets": {"list": rows}},
        }
        return httpx.Response(
            200,
            text=f"""
            <script id="brickfact-public-data">{json.dumps(state)}</script>
            <a href="/sets/lego-rivendell-10316"></a>
            <a href="/sets/lego-concorde-10318"></a>""",
        )

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        quotes = list(d.brickfact(client, t.catalog(db), NOW))
    assert {o.market for _, o in quotes} == {"LEGO", "Best Buy", "Walmart"}
    assert all(o.id == "10316" and o.total is None and str(o.price) == "300.99" for _, o in quotes)


def test_brickdiscounts_age_and_pagination(db):
    def reply(request):
        age = "2 hours" if request.url.query else "24 hours"
        return httpx.Response(
            200,
            text=f"""
            <article class="deal-card"><span class="deal-setnum">10316</span>
            <span class="retailer">eBay</span><b class="deal-price">$299</b>
            <time class="deal-asof">Checked {age} ago</time></article>""",
        )

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        ((seen, offer),) = d.brickdiscounts(client, t.catalog(db), NOW)
    assert seen == NOW - 7200 and offer.market == "eBay" and offer.condition == "Unconfirmed new"


def test_slickdeals_checks_dates_and_merchant(db):
    feed = "".join(
        f"""<item><title>LEGO Rivendell (10316) 6167 pieces $299.50</title>
        <link>https://slickdeals.net/f/123-title?ref=feed</link>
        <description>https://www.target.com/lego</description>
        <pubDate>{formatdate(ts)}</pubDate></item>"""
        for ts in [NOW - 30, NOW + 5, NOW - d.MAX_AGE]
    )

    def reply(request):
        return httpx.Response(200, text=f"<rss><channel>{feed}</channel></rss>")

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        ((seen, offer),) = d.slickdeals(client, t.catalog(db), NOW)
    assert seen == NOW - 30 and offer.market == "Target" and offer.url.endswith("123-title")


@pytest.mark.parametrize(
    "title",
    [
        "10316 and 10318 $200",
        "10316 $100 off",
        "10316 $150 was $300",
        "10316 $250 used",
        "10316 $250 CAD",
        "10316 $250 YMMV",
        "10316 $250 after rebate",
        "10316 display case $150",
        "10316 $250 + coupon",
        "10316-2 $250",
        "10316 $500",
    ],
)
def test_ambiguous_or_ineligible_reports(db, title):
    assert not d.community_offer("r/legodeal", t.catalog(db), title, POST)


def test_reddit_oauth_filters_removed_and_expired(db, monkeypatch):
    for key in sources.KEYS["r/legodeal"]:
        monkeypatch.setenv(key, "example")

    def reply(request):
        if request.method == "POST":
            assert request.url.host == "www.reddit.com" and b"client_credentials" in request.content
            return httpx.Response(200, json={"access_token": "test-token"})
        assert (
            request.url.host == "oauth.reddit.com"
            and request.headers["Authorization"] == "Bearer test-token"
        )
        post = {
            "created_utc": NOW - 30,
            "title": "[US Mercari] Rivendell 10316 $269",
            "permalink": "/r/legodeal/comments/abc/",
        }
        children = [
            {"data": post | override}
            for override in [
                {},
                {"removed_by_category": "spam"},
                {"link_flair_text": "Expired"},
                {"created_utc": NOW - 90000},
            ]
        ]
        return httpx.Response(200, json={"data": {"children": children}})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        ((_, offer),) = d.reddit(client, t.catalog(db), NOW)
    assert offer.market == "Mercari" and offer.price == 269


def test_brickpicker_only_watched_or_requested_in_stock(db, monkeypatch):
    monkeypatch.setenv("BRICKPICKER_KEY", "example")
    monkeypatch.setattr(d, "PROVIDERS", {"BrickPicker": d.brickpicker})
    requests = []

    def reply(request):
        assert request.headers["Authorization"] == "Bearer example"
        number = request.url.path.split("/")[-2]
        requests.append(number)
        if number == "10318":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "data": {
                    "setNumber": int(number),
                    "walmart": {"inStock": number == "10316", "price": 299},
                }
            },
        )

    items = t.catalog(db)
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        t.refresh_reports(db, client, items.values(), [items["10294"], items["10318"]], ZIP, NOW)
        assert requests == ["10294", "10318"] and not t.listings(db, t.settings(db), NOW)
        t.refresh_reports(db, client, [items["10316"]], [], ZIP, NOW, ["10316"])
    assert requests[-1] == "10316"
    assert t.listings(db, t.settings(db), NOW)[0][1].market == "Walmart"


def test_reports_filter_before_grouping_and_dedupe_alerts(db, monkeypatch):
    def reports(client, items, stamp):
        for number in ("10316", "10318"):
            if number in items:
                for price, age in [(300, 60), (230, 120)]:
                    yield (
                        stamp - age,
                        d.quote_for(
                            items[number],
                            "eBay",
                            price,
                            "https://brickdiscounts.com/",
                            "BrickDiscounts",
                        ),
                    )

    def other(client, items, stamp):
        yield (
            stamp,
            d.quote_for(items["10316"], "eBay", 310, "https://slickdeals.net/f/123", "Slickdeals"),
        )

    monkeypatch.setattr(d, "PROVIDERS", {"BrickDiscounts": reports, "Slickdeals": other})
    items = t.catalog(db)
    t.refresh_reports(db, None, items.values(), [], ZIP, NOW)
    entries = t.listings(db, t.settings(db), NOW)
    assert len(entries) == 3
    assert t.discounts(entries, items, NOW, delivered=False)[0].price == 300
    assert (
        t.discounts(entries, items, NOW, delivered=False, providers=["Slickdeals"])[0].price == 310
    )
    assert not t.discounts(entries, items, NOW, delivered=True)
    assert not t.discounts(entries, items, NOW, delivered=False, qualified=True)
    assert not t.discounts(entries, items, NOW + t.DAY + 1, delivered=False)
    messages = t.notify(db, entries, {}, NOW)
    assert (
        len(messages) == 1
        and "via BrickDiscounts" in messages[0]
        and "reported price" in messages[0]
    )
    assert not t.notify(db, entries, {}, NOW)
    t.refresh_reports(db, None, [items["10316"]], [], ZIP, NOW, only=["10316"])
    assert len(t.listings(db, t.settings(db), NOW)) == 3


def test_failed_feed_keeps_cache_but_cannot_alert(db, monkeypatch):
    monkeypatch.setattr(t, "time", lambda: NOW)
    monkeypatch.setattr(sources, "ready", lambda source: source == "BrickFact")

    def failed(*args):
        raise ValueError("sensitive details")

    monkeypatch.setattr(d, "PROVIDERS", {"BrickFact": failed})
    item = t.catalog(db)["10316"]
    t.record(
        db,
        item.number,
        d.quote_for(item, "Walmart", 290, "https://brickfact.com/", "BrickFact"),
        "BrickFact",
        ZIP,
        NOW - 10,
    )
    assert not t.refresh(db)
    assert t.listings(db, t.settings(db), NOW)
    status = db.execute("SELECT status FROM runs WHERE source='BrickFact'").fetchone()[0]
    assert "Failed" in status and "sensitive" not in status


def test_manual_reddit_post_does_not_alert(db):
    items = t.catalog(db)
    title = "[US Target] 10316 $290"
    for link in [
        "https://example.org/",
        POST.replace("reddit.com", "reddit.com.fake"),
        "https://[invalid",
    ]:
        assert not t.save_reddit_report(db, items, title, link, ZIP, NOW)
    assert t.save_reddit_report(db, items, title, POST, ZIP, NOW) == "10316"
    entries = t.listings(db, t.settings(db), NOW)
    assert t.discounts(entries, items, NOW, delivered=False, providers=["r/legodeal (manual)"])
    assert not t.notify(db, entries, {}, NOW)

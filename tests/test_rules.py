import re
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path

import pytest

import tracker as t
from deals import Benchmark, Offer, Settings, complaints, evaluate, issues

with closing(t.connect(":memory:")) as db:
    items = t.catalog(db)
item = items["10316"]
cfg = Settings(zip_code="10001")
o = Offer(
    id="1",
    market="eBay",
    title="LEGO Rivendell 10316 sealed",
    shipping=0,
    fees=0,
    price=300,
    condition="Sealed",
    seller="test",
    feedback=100,
    positive=99,
    domestic=True,
)


@pytest.mark.parametrize("line", Path(__file__).with_name("listings.txt").read_text().splitlines())
def test_titles(line):
    n = next((n for n in items if re.search(rf"\b{n}\b", line)), "10316")
    assert (not issues(items[n], line[2:], "Sealed")) == (line[0] == "+")


@pytest.mark.parametrize(
    "msrp,limit", [(40, "26"), (50, "35"), (100, "75"), (200, "150"), (400, "300"), (1000, "800")]
)
def test_tiers(msrp, limit):
    i = item.model_copy(update={"msrp": D(msrp)})
    x = o.model_copy(update={"price": D(limit)})
    assert evaluate(i, x, cfg).qualifies
    assert not evaluate(i, x.model_copy(update={"fees": D(".01")}), cfg).qualifies


@pytest.mark.parametrize(
    "change",
    [
        {"positive": D("98.99")},
        {"feedback": 99},
        {"shipping": None},
        {"fees": None},
        {"protected": False},
        {"active": False},
        {"fixed": False},
        {"domestic": False},
        {"price": D(89)},
        {"seller": ""},
        {"condition": "Unknown"},
    ],
)
def test_review(change):
    assert evaluate(item, o.model_copy(update=change), cfg).grade == "Review"


def test_history():
    for price, count, grade in [
        (400, 9, "Limited history"),
        (400, 10, "Exceptional"),
        (340, 10, "Great deal"),
        (310, 12, "Good deal"),
        (299, 10, "Normal market price"),
    ]:
        assert evaluate(item, o, cfg, Benchmark(median=price, count=count)).grade == grade
    used = o.model_copy(
        update={"condition": "Complete used", "title": "LEGO 10316 Rivendell used 100% complete"}
    )
    assert not evaluate(item, used, cfg).qualifies
    assert evaluate(item, used, Settings(used=True)).qualifies
    assert issues(item, "LEGO 10316 Rivendell used 95% complete", "Complete used")


def test_negative():
    entry = {"commentType": "NEGATIVE", "feedbackComment": {"commentText": "Missing pieces"}}
    assert not complaints([entry])
    assert complaints([entry, entry])
    assert complaints(
        [{"commentType": "NEUTRAL", "feedbackComment": {"commentText": "counterfeit bricks"}}]
    )


def test_refresh_and_alerts():
    with closing(t.connect(":memory:")) as db:
        now = 2000000
        t.record(db, "10316", o, "Live", cfg.zip_code, now)
        entries = t.listings(db, cfg, now)
        assert not t.notify(db, entries, {"10316": D(280)}, now)
        assert t.notify(db, entries, {}, now)
        assert not t.notify(db, entries, {}, now)
        for price, seller, alert in [
            (299, "test", False),
            (285, "test", True),
            (284, "new", True),
            (290, "other", False),
        ]:
            x = o.model_copy(update={"price": D(price), "seller": seller})
            t.record(db, "10316", x, "Live", cfg.zip_code, now)
            assert bool(t.notify(db, t.listings(db, cfg, now), {}, now)) == alert
        assert not t.listings(db, cfg, now + 6 * t.HOUR)[0][2].qualifies
        assert not t.listings(db, Settings(zip_code="10002"), now)[0][2].qualifies

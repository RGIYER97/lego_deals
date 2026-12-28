from contextlib import closing
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

import finder
import ratings
import tracker as t
from deals import AlertRules, Benchmark, D, FanRating, Offer, Settings, evaluate

NOW = 1800000000
CFG = Settings(zip_code="10001")
OFFER = Offer(
    id="first",
    market="eBay",
    title="LEGO Rivendell 10316 sealed",
    condition="Sealed",
    seller="shop",
    positive=100,
    feedback=600,
    comments_checked=10,
    domestic=True,
    price=300,
    shipping=0,
    fees=0,
)


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as conn:
        t.save_config(conn, CFG)
        yield conn


def test_fan_scores_by_variant_and_site(db, monkeypatch):
    monkeypatch.setenv("BRICKSET_KEY", "test")
    item = t.catalog(db)["10316"]
    other = item.model_copy(update={"number": "10316-2"})
    t.save_item(db, other)
    calls = []

    def respond(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "matches": 2,
                    "sets": [
                        {"year": item.year, "number": "10316", "rating": 4.8, "ratingCount": 42},
                        {
                            "year": item.year,
                            "number": "10316",
                            "numberVariant": 2,
                            "rating": 5,
                            "ratingCount": 0,
                        },
                    ],
                },
            )
        scores = [
            ("brickset.com", 60),
            ("www.brickarchitect.com", 70),
            ("www.brickarchitect.com", 70),
            ("brickarchitect.com", 90),
            ("amazon.com", 100),
            ("brickset.com.example.org", 5),
            ("bricknerd.com", None),
        ]
        return httpx.Response(
            200,
            json={
                "set_id": item.variant,
                "reviews": [
                    {"rating_converted": v, "review_url": "https://" + host + "/review"}
                    for host, v in scores
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        for stamp in (NOW, NOW + 100):
            ratings.refresh(db, client, [item], stamp)
        assert calls == ["POST", "GET"]
    catalog = t.catalog(db)
    assert catalog[other.number].stars is None
    rated = catalog[item.number]
    assert rated.stars == D("4.4")
    assert {r.site: r.votes for r in rated.ratings} == {"Brickset": 42, "Brick Architect": None}
    assert "ratings" not in rated.model_dump()
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "status": "success",
                    "matches": 2,
                    "sets": [{"year": item.year, "number": "10316"}],
                    "set_id": other.variant,
                    "reviews": [],
                },
            )
        )
    ) as client:
        ratings.refresh(db, client, [item], NOW + 5 * ratings.WEEK)
    assert t.catalog(db)[item.number].ratings == rated.ratings


def test_unrated_set_is_cached_and_retried(db):
    item = t.catalog(db)["10316"]
    calls = []

    def missing(req):
        calls.append(req.url.path)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(missing)) as client:
        for stamp in (NOW, NOW + 1, NOW + 4 * ratings.WEEK):
            ratings.refresh(db, client, [item], stamp, year_limit=0)
    assert calls == ["/api/sets/10316-1"] * 2
    assert t.catalog(db)["10316"].stars is None


@pytest.mark.parametrize(
    "changes,label,reliable,risky",
    [
        ({}, "Strong", True, False),
        ({"comments_checked": None}, "Meets minimums", True, False),
        ({"feedback": None, "feedback_count": 10000}, "Count only", False, False),
        ({"seller": ""}, "Unknown", False, False),
        ({"positive": 98}, "Below minimum", False, True),
        ({"feedback": 75}, "Below minimum", False, True),
        ({"concerns": ["Authenticity complaints (1)"]}, "Complaint flags", False, True),
    ],
)
def test_seller_evidence(db, changes, label, reliable, risky):
    item = t.catalog(db)["10316"]
    r = evaluate(item, OFFER.model_copy(update=changes), CFG)
    assert (r.reliability, r.reliable, r.risky) == (label, reliable, risky)
    assert bool(r.evidence["Seller evidence"]) == reliable
    assert r.qualifies == reliable


def test_partial_charges_and_unverified_msrp(db):
    item = t.catalog(db)["10316"]
    partial = OFFER.model_copy(update={"fees": None, "shipping": D(60)})
    r = evaluate(item, partial, CFG)
    full = evaluate(item, OFFER, CFG)
    assert r.score < full.score and r.evidence["Checkout costs"] == 15
    assert r.points["Retail discount"] < full.points["Retail discount"]
    provisional = evaluate(item.model_copy(update={"verified": False}), OFFER, CFG)
    assert provisional.score == full.score
    assert provisional.confidence_score < full.confidence_score
    assert not t.notify(db, [(item, partial, r, None, "Live", NOW)], {}, NOW)


def test_store_comparison_requires_matching_charges_and_prefers_sold_data(db):
    def save(offer):
        t.record(db, "10316", offer, "Live", CFG.zip_code, NOW)

    def score():
        return next(e[2] for e in t.listings(db, CFG, NOW) if e[1].market == "eBay")

    save(OFFER)
    rival = OFFER.model_copy(update={"market": "Target", "price": D(400)})
    save(rival.model_copy(update={"fees": None}))
    assert score().points["Market comparison"] is None
    save(rival)
    assert score().points["Market comparison"] == 10 and score().comparison_store == "Target"
    sold = Benchmark(median=450, count=10)
    db.execute(
        "INSERT INTO benchmarks VALUES(?,?,?,?)", ("10316", "Sealed", NOW, sold.model_dump_json())
    )
    assert score().points["Market comparison"] == 20 and not score().comparison_store


def entry(item, **changes):
    offer = OFFER.model_copy(update=changes)
    return item, offer, evaluate(item, offer, CFG), None, "Live", NOW


def test_alerts_and_saved_search_use_stars_score_and_quality(db):
    item = t.catalog(db)["10316"]
    rules = AlertRules(
        min_score=50,
        min_confidence=80,
        min_stars="4.5",
        watched_only=True,
        delivered_only=True,
        reliable_only=True,
        qualified_only=True,
        savings=150,
    )
    t.save_config(db, Settings(zip_code=CFG.zip_code, alerts=rules))
    watched = {"10316": None}

    def notify(watches, **changes):
        return t.notify(db, [entry(item, **changes)], watches, NOW)

    filters = finder.Filters(min_score=50, min_stars=D("4.5"))
    finder.save_search(db, "Quality", filters)

    def matches():
        picks = finder.offers([entry(item)], NOW, CFG)
        return finder.shortlist(picks, CFG, finder.saved_searches(db)["Quality"])

    assert not notify(watched) and not matches()
    item.ratings = [
        FanRating(
            site="Brickset",
            stars="4.6",
            votes=4,
            url="https://brickset.com/sets/10316-1",
            checked=NOW,
        )
    ]
    assert matches()
    assert not notify({})
    assert not notify(watched, shipping=None)
    assert not notify(watched, feedback=None)
    assert not notify(watched, feedback=100)
    (alert,) = notify(watched)
    assert (
        "★ 4.6/5" in alert
        and "Seller Strong" in alert
        and "Quality 80/100 · Confidence 90/100" in alert
    )
    assert not notify(watched)


def test_repeat_drop_and_reset(db):
    item = t.catalog(db)["10316"]
    t.save_config(db, Settings(alerts=AlertRules(repeat_drop=10, seller_changes=False)))

    def check(price, seller="Shop"):
        return t.notify(db, [entry(item, price=D(price), seller=seller)], {}, NOW)

    assert check(300)
    assert not check(299, "Other")
    assert not check(271)
    assert "Down $30.00" in check(270)[0]
    assert not check(380)
    assert check(300)


@pytest.mark.parametrize(
    "values",
    [
        {"protected": False},
        {"positive": 97},
        {"concerns": ["Shipping complaints (2)"]},
        {"price": D(100)},
        {"price": D("499.99")},
    ],
)
def test_risk_exclusions_apply_even_with_loose_alerts(db, values):
    t.save_config(db, Settings(alerts=AlertRules(min_off=0)))
    row = entry(t.catalog(db)["10316"], **values)
    assert not t.notify(db, [row], {}, NOW)


def test_save_rules_in_dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    app = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30
    ).run()
    app.sidebar.radio[0].set_value("Alerts").run()
    next(w for w in app.number_input if w.label == "Minimum deal quality").set_value(60)
    next(w for w in app.checkbox if w.label == "Watchlist only").check()
    next(w for w in app.button if w.label == "Save alert rules").click().run()
    assert not app.exception
    with closing(t.connect()) as db:
        rules = t.settings(db).alerts
        assert rules.min_score == 60 and rules.watched_only


def test_preview_respects_freshness_without_sending_or_rearming(db):
    t.save_watch(db, "10316", 320, 310)
    t.record(db, "10316", OFFER, "Live", CFG.zip_code, NOW)
    assert len(t.alert_preview(db, CFG, NOW + 1)) == 1
    assert not t.alert_preview(db, CFG, NOW + 6 * t.HOUR)
    assert not db.execute("SELECT * FROM notices").fetchall()
    assert t.notify(db, t.listings(db, CFG, NOW), t.watchlist(db), NOW)
    assert len(t.alert_preview(db, CFG, NOW + 1)) == 1
    assert not t.notify(db, t.listings(db, CFG, NOW), t.watchlist(db), NOW)


def test_official_lego_store_is_identified_without_inventing_feedback(db):
    sale = OFFER.model_copy(
        update={"market": "LEGO", "positive": None, "seller": "", "feedback": None}
    )
    t.record(db, "10316", sale, "LEGO US Sale", CFG.zip_code, NOW)
    result = t.listings(db, CFG, NOW)[0][2]
    assert result.reliability == "LEGO direct"
    assert not result.reliable and result.evidence["Seller evidence"] == 20

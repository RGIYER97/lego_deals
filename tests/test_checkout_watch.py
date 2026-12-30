import csv
from contextlib import closing
from io import StringIO
from time import time

import pytest
from streamlit.testing.v1 import AppTest

import finder as f
import tracker as t
from deals import AlertRules, D, Offer, Settings, evaluate

CFG = Settings(zip_code="10001")
NOW = 1800000000


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as db:
        t.save_config(db, CFG)
        yield db


def quote(db, price, market="Amazon", stamp=NOW, origin="Live", **extra):
    item = t.catalog(db)["10316"]
    values = {
        "id": market,
        "market": market,
        "title": "LEGO 10316 Rivendell sealed",
        "price": price,
        "condition": "Sealed",
        "domestic": True,
    }
    offer = Offer(**{**values, **extra})
    return item, offer, evaluate(item, offer, CFG), None, origin, stamp


@pytest.mark.parametrize(
    "sort", ["Lowest price", "Price per piece", "Most saved", "Biggest discount"]
)
def test_estimate_changes_winning_store_without_changing_real_quotes(db, sort):
    entries = [quote(db, 290, shipping=5), quote(db, 300, "Target", shipping=0, fees=0)]
    quotes = list(f.offers(entries, NOW, CFG))
    assert f.shortlist(quotes, CFG, f.Filters(sort=sort))[0][0].price == 295
    filters = f.Filters(sort=sort, allowance=D("8.99"))
    delivered, estimate = f.shortlist(quotes, CFG, filters)[0]
    assert delivered.display_cost == 300 and delivered.allowance == 0
    assert estimate.display_cost == D("303.99") and estimate.display_savings == 196
    assert estimate.offer.total is None and estimate.price == 295
    assert estimate.result == quotes[0].result and quotes[0].allowance == 0
    assert f.checkout_total(estimate, 5) == 300
    assert (
        f.shortlist(quotes, CFG, f.Filters(allowance=D(5), sort=sort))[0][0].offer.market
        == "Target"
    )


@pytest.mark.parametrize(
    "criteria", [{"budget": D(349)}, {"percent": 30}, {"savings": 150}, {"delivered": True}]
)
def test_estimates_respect_filters(db, criteria):
    quotes = list(f.offers([quote(db, 340)], NOW, CFG))
    assert not f.shortlist(quotes, CFG, f.Filters(allowance=D(10), **criteria))


def test_no_estimated_deal_at_retail_and_search_roundtrip(db):
    quotes = list(f.offers([quote(db, 390)], NOW, CFG))
    filters = f.Filters(allowance=D("9.99"), thresholds=True)
    f.save_search(db, "With fees", filters)
    assert f.saved_searches(db)["With fees"] == filters
    assert f.shortlist(quotes, CFG, filters)
    assert not f.shortlist(quotes, CFG, f.Filters(allowance=D(10), thresholds=True))
    assert not f.shortlist(quotes, CFG, f.Filters(allowance=D("109.99")))


def test_visit_and_csv_keep_estimate_separate(db):
    prior = list(f.offers([quote(db, 300)], NOW, CFG))
    db.commit()
    baseline = f.start_visit(db, prior, NOW)
    groups = f.shortlist(f.offers([quote(db, 295)], NOW, CFG), CFG, f.Filters(allowance=D(10)))
    (row,) = csv.DictReader(StringIO(f.export_picks(groups, CFG, baseline).decode("utf-8-sig")))
    assert row["Since last visit"] == "Down $5.00"
    assert row["Known cost USD"] == "295" and row["Estimated total USD"] == "305"
    assert row["Estimated savings USD"] == "194.99"
    assert not row["Shipping USD"] and not row["Delivered USD"]


def test_watch_progress_uses_cent_ceiling_and_existing_charges(db):
    entry = quote(db, 345, shipping=5)
    watches = {"10316": None}
    check = t.watch_progress([entry], watches, {}, NOW, CFG.alerts)["10316"]
    assert check.gap == D("0.01") and not check.matches
    assert not t.notify(db, [entry], watches, NOW)
    lower = quote(db, "344.99", shipping=5)
    assert t.watch_progress([lower], watches, {}, NOW, CFG.alerts)["10316"].matches
    assert t.notify(db, [lower], watches, NOW)


def test_watch_prefers_achievable_target_and_keeps_delivered_distinct(db):
    watched = {"10316": D(300)}
    partial = quote(db, 270, fees=0)
    complete = quote(db, 300, "Target", shipping=6, fees=0)

    def check(rows, targets=None):
        return t.watch_progress(rows, watched, targets or {}, NOW, CFG.alerts)["10316"]

    assert check([partial]).blockers == ("Delivery cost missing",)
    nearest = check([partial, complete])
    assert nearest.gap == 6 and nearest.offer.market == "Target"
    either = check([partial, complete], {"10316": D(275)})
    assert either.matches and either.basis == "item" and either.offer.market == "Amazon"
    assert check([partial], {"10316": D(100)}).basis == "delivered"
    item_only = t.watch_progress([partial], {"10316": None}, {"10316": D(100)}, NOW, CFG.alerts)
    assert item_only["10316"].price_conflict
    assert not db.execute("SELECT * FROM notices").fetchall()
    assert not db.execute("SELECT * FROM target_hits").fetchall()


def test_watch_explains_smart_rules_and_excludes_ineligible_offers(db):
    watched = {"10316": None}
    rules = AlertRules(min_stars=4, min_score=99, delivered_only=True, reliable_only=True)
    entries = [
        quote(db, 300),
        quote(db, 220, stamp=NOW - t.DAY - 1),
        quote(db, 240, origin="Manual"),
        quote(db, 200, positive=90),
        quote(db, 140),
        quote(db, 190, protected=False),
    ]
    check = t.watch_progress(entries, watched, {}, NOW, rules)["10316"]
    assert check.offer.price == 300 and not check.matches
    assert set(check.blockers) == {
        "Fan rating missing",
        "Seller minimums unconfirmed",
        "Deal quality below 99",
        "Delivery cost missing",
    }
    assert not t.watch_progress(entries[1:], watched, {}, NOW, rules)
    assert not t.watch_progress(entries, {}, {}, NOW, rules)


def test_watch_editor_and_estimate_on_dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db:
        t.save_config(db, CFG)
        t.record(db, "10316", quote(db, 300)[1], "Live", CFG.zip_code, int(time()))
        t.save_watch(db, "10316", None, 295)
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.number_input(key="find_allowance").set_value(8.99).run()
    app.button(key="inspect_10316").click().run()
    assert not app.exception
    assert app.dataframe[0].value["With estimate"].iloc[0] == 308.99
    assert any("$308.99" in w.value for w in app.text)
    app.sidebar.radio[0].set_value("Watchlist").run()
    assert any("Needs a $5.00 price drop" in w.value for w in app.text)
    app.number_input(key="item_target10316").set_value(300)
    app.button(key="save_watch10316").click().run()
    assert not app.exception
    assert any(w.value == "Matches now" for w in app.success)
    with closing(t.connect()) as db:
        assert not db.execute("SELECT * FROM notices").fetchall()
        assert t.item_targets(db)["10316"] == 300


def test_price_drop_sort_uses_actual_cost_and_preserves_rivals(db):
    original = [quote(db, 400), quote(db, 250, "Target"), quote(db, 275, "Walmart")]
    baseline = f.start_visit(db, list(f.offers(original, NOW, CFG)), NOW)
    current = [
        quote(db, 340),
        quote(db, 200, "Target"),
        quote(db, 275, "Walmart"),
        quote(db, 180, "LEGO"),
    ]
    filters = f.Filters(sort="Lowest price", allowance=D(8))
    groups = f.shortlist(f.offers(current, NOW, CFG), CFG, filters)
    rank = f.ranking(CFG, filters.sort)
    new, drops = f.changes_since(groups, baseline, rank)
    assert new[0][0].offer.market == "LEGO"
    assert drops[0][0].offer.market == "Target"
    highest = f.rank_drops(drops, baseline, rank, order="Largest $ drop")
    assert highest[0][0].offer.market == "Amazon" and len(highest[0]) == 4
    assert baseline.drop(highest[0][0]) == 60
    percent = f.rank_drops(drops, baseline, rank, order="Largest % drop")
    assert percent[0][0].offer.market == "Target"
    assert f.rank_drops(drops, baseline, rank, minimum=60) == highest
    assert not f.rank_drops(drops, baseline, rank, minimum=D("60.01"))
    (row,) = csv.DictReader(StringIO(f.export_picks(percent, CFG, baseline).decode("utf-8-sig")))
    assert row["Previous known cost USD"] == "250" and row["Price drop USD"] == "50"
    assert D(row["Price drop percent"]) == 20


def test_changed_charge_coverage_cannot_be_a_drop(db):
    original = [quote(db, 400, shipping=10, fees=0)]
    visit = f.start_visit(db, list(f.offers(original, NOW, CFG)), NOW)
    current = list(f.offers([quote(db, 250, fees=0)], NOW, CFG))
    assert visit.previous(current[0]) is None
    assert not f.rank_drops([current], visit, f.ranking(CFG, "Recommended"))


def test_drop_controls_require_real_savings_and_recover_when_cleared(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    now = int(time())
    with closing(t.connect()) as db:
        t.save_config(db, CFG)
        before = [quote(db, 400), quote(db, 250, "Target")]
        f.start_visit(db, list(f.offers(before, NOW, CFG)), now - 60)
        with db:
            for entry in (quote(db, 340), quote(db, 200, "Target")):
                t.record(db, "10316", entry[1], "Live", CFG.zip_code, now)
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.segmented_control(key="find_changes").set_value("Price drops").run()
    app.selectbox(key="find_drop_sort").set_value("Largest $ drop").run()
    app.number_input(key="find_drop_min").set_value(61.0).run()
    assert not app.exception and any("Lower the minimum" in x.value for x in app.info)
    app.number_input(key="find_drop_min").set_value(60.0).run()
    app.button(key="inspect_10316").click().run()
    assert not app.exception
    assert any("Previously $400.00" in x.value for x in app.text)


@pytest.mark.parametrize(
    "extra,expected",
    [
        ({}, 10),
        ({"shipping": 5}, 10),
        ({"us_shipping": 4}, 6),
        ({"us_shipping": 15}, 0),
        ({"shipping": 0, "fees": 0}, 0),
        ({"shipping": 3, "us_shipping": 5, "fees": 1}, 0),
    ],
)
def test_allowance_is_shared_by_grid_and_alerts(db, extra, expected):
    e = quote(db, 300, **extra)
    original = e[1].model_dump()
    (pick,) = f.offers([e], NOW, CFG)
    rules = AlertRules(allowance=10)
    check = t.watch_progress([e], {"10316": None}, {}, NOW, rules)["10316"]
    assert check.extra == expected
    assert pick.with_allowance(D(10)).display_cost == check.estimated_cost
    assert e[1].model_dump() == original


def test_allowance_watch_price_boundary_and_target_basis(db):
    rules = AlertRules(allowance=5)

    def check(price, goal=None):
        return t.watch_progress(
            [quote(db, price)],
            {"10316": goal},
            {"10316": D(345)} if goal is None else {},
            NOW,
            rules,
        )["10316"]

    assert check(345).gap == D("0.01")
    assert check("344.99").matches
    assert check("344.99", 350).blockers == ("Delivery cost missing",)
    assert check(300).basis == "item"


def test_changing_allowance_cannot_manufacture_price_drops(db):
    current = quote(db, 345)
    other = quote(db, 360, "Target", shipping=0, fees=0)
    t.save_config(db, CFG.model_copy(update={"alerts": AlertRules(allowance=3)}))
    (first,) = t.notify(db, [current, other], {}, NOW)
    assert "$345.00" in first and "Est. $348.00" in first
    assert D(db.execute("SELECT price FROM target_hits").fetchone()[0]) == 345
    for allowance in (10, 0):
        t.save_config(db, CFG.model_copy(update={"alerts": AlertRules(allowance=allowance)}))
        assert not t.notify(db, [current, other], {}, NOW)
    assert len(t.notify(db, [quote(db, 315)], {}, NOW)) == 1


def test_allowance_can_change_best_store_and_never_confirms_delivery(db):
    cfg = Settings(zip_code="10001", alerts=AlertRules(allowance=10))
    t.save_config(db, cfg)
    entries = [quote(db, 300), quote(db, 305, "Target", shipping=0, fees=0)]
    for _, offer, *_ in entries:
        t.record(db, "10316", offer, "Live", CFG.zip_code, NOW)
    assert t.alert_preview(db, cfg, NOW)[0][1].market == "Target"
    assert "Target" in t.notify(db, entries, {}, NOW)[0]
    assert not t.alert_preview(
        db, cfg.model_copy(update={"alerts": AlertRules(allowance=10, min_off=40)}), NOW
    )
    assert not t.notify(db, [entries[0]], {"10316": D(320)}, NOW)


def test_preview_saves_only_on_request_and_filters_survive_navigation(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        t.record(db, "10316", quote(db, 345)[1], "Live", CFG.zip_code, int(time()))
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=25).run()
    app.text_input(key="find_query").set_value("Rivendell")
    app.selectbox(key="find_sort").set_value("Lowest price")
    app.checkbox(key="deal_layout").check().run()
    assert not app.exception and app.dataframe[0].value["Price"].tolist() == [345]
    app.sidebar.radio[0].set_value("Alerts").run()
    next(w for w in app.number_input if w.label == "Alert allowance ($)").set_value(5)
    next(w for w in app.main.button if w.label == "Preview without saving").click().run()
    assert not app.exception and any("0 matching sets vs 1 saved" in w.value for w in app.info)
    with closing(t.connect()) as db:
        assert not t.settings(db).alerts.allowance
        assert not db.execute("SELECT * FROM notices").fetchall()
        assert not db.execute("SELECT * FROM target_hits").fetchall()
    next(w for w in app.main.button if w.label == "Save alert rules").click().run()
    with closing(t.connect()) as db:
        assert t.settings(db).alerts.allowance == 5
    app.sidebar.radio[0].set_value("Deals").run()
    assert not app.exception
    assert app.text_input(key="find_query").value == "Rivendell"
    assert app.selectbox(key="find_sort").value == "Lowest price"
    assert app.checkbox(key="deal_layout").value


def test_store_overrides_before_ranking_and_alerting(db):
    from deals import StorePreferences

    entries = [
        quote(db, 340),
        quote(db, 344, "Target"),
        quote(db, 346, "Walmart", shipping=0, fees=0),
    ]
    cfg = Settings(
        zip_code="10001",
        alerts=AlertRules(allowance=9),
        stores=StorePreferences(allowances={"Amazon": 12, "Target": 0}),
    )
    t.save_config(db, cfg)
    for _, offer, *_ in entries:
        t.record(db, "10316", offer, "Live", cfg.zip_code, NOW)
    quotes = list(f.offers(entries, NOW, cfg))
    filters = f.Filters(sort="Lowest price", allowance=D(9))
    (group,) = f.shortlist(quotes, cfg, filters)
    assert [(m.offer.market, m.display_cost) for m in group] == [
        ("Target", 344),
        ("Walmart", 346),
        ("Amazon", 352),
    ]
    assert t.alert_preview(db, cfg, NOW)[0][1].market == "Target"
    assert "Target" in t.notify(db, entries, {}, NOW)[0]
    check = t.watch_progress(entries, {"10316": None}, {}, NOW, cfg.alerts, stores=cfg.stores)[
        "10316"
    ]
    assert check.matches and check.offer.market == "Target"
    assert t.settings(db) == cfg


def test_muted_stores_and_estimate_credit(db):
    from deals import StorePreferences

    entries = [quote(db, 305), quote(db, 310, "Target"), quote(db, 340, "eBay", us_shipping=D(4))]
    cfg = Settings(
        zip_code="10001", stores=StorePreferences(excluded=["Amazon"], allowances={"eBay": 10})
    )
    t.save_config(db, cfg)
    quotes = list(f.offers(entries, NOW, cfg))
    (group,) = f.shortlist(quotes, cfg, f.Filters(sort="Lowest price"))
    assert group[0].offer.market == "Target" and not group[0].other_store
    assert group[1].display_cost == 350 and group[1].allowance == 6
    assert not f.shortlist(quotes, cfg, f.Filters(stores=("Amazon",)))
    assert len(quotes) == 3
    assert not t.notify(db, [entries[0], entries[2]], {}, NOW)
    assert "Target" in t.notify(db, entries, {}, NOW)[0]
    assert not t.watch_progress(
        entries[:1], {"10316": None}, {}, NOW, cfg.alerts, stores=cfg.stores
    )


def test_store_preview_then_save_and_reopen_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        for entry in [quote(db, 300), quote(db, 310, "Target")]:
            t.record(db, "10316", entry[1], "Live", CFG.zip_code, int(time()))
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()

    def click(label):
        next(w for w in app.main.button if w.label == label).click().run()
        assert not app.exception

    app.sidebar.radio[0].set_value("Settings").run()
    app.multiselect(key="muted_stores").set_value(["Amazon"])
    app.multiselect(key="store_allowances").set_value(["Target"]).run()
    app.number_input(key="custom_shipping_Target").set_value(5)
    click("Preview store changes")
    assert app.dataframe[0].value["Proposed price"].tolist() == [315]
    with closing(t.connect()) as db:
        assert t.settings(db) == CFG
    click("Save store preferences")
    click("Save settings")
    with closing(t.connect()) as db:
        cfg = t.settings(db)
        assert cfg.stores.excluded == ["Amazon"] and cfg.stores.allowances == {"Target": 5}
        assert cfg.alerts == CFG.alerts
    app.sidebar.radio[0].set_value("Deals").run()
    assert not app.exception and any("Muted stores" in caption.value for caption in app.caption)


def test_extra_stores_relax_price_limits_and_keep_safeguards(db):
    from deals import StorePreferences

    cfg = Settings(
        zip_code="10001", stores=StorePreferences(excluded=["LEGO"], allowances={"Target": 5})
    )
    entries = [
        quote(db, 290),
        quote(db, 300, "Target"),
        quote(db, 299, "Target"),
        quote(db, 280, "LEGO"),
        quote(db, 275, "Walmart", condition="Unconfirmed new"),
        quote(db, 250, "eBay", positive=80),
    ]
    quotes = list(f.offers(entries, NOW, cfg))
    filters = f.Filters(budget=D(295), stores=("Amazon",))
    (group,) = f.shortlist(quotes, cfg, filters)
    (extra,) = f.more_stores(group, quotes, cfg, filters)
    assert extra.offer.market == "Target" and extra.display_cost == 304
    assert not f.more_stores(group, quotes, cfg, f.Filters(delivered=True))
    assert not f.more_stores(group, quotes, cfg, f.Filters(trusted=True))
    assert len(group) == 1


def test_more_stores_dialog_keeps_filters(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        for entry in [quote(db, 300), quote(db, 310, "Target")]:
            t.record(db, "10316", entry[1], "Live", CFG.zip_code, int(time()))
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.number_input(key="find_budget").set_value(305).run()
    app.button(key="inspect_10316").click().run()
    assert not app.exception and len(app.dataframe[0].value) == 1
    app.checkbox(key="more_stores_10316").check().run()
    assert not app.exception
    assert app.dataframe[0].value["Outside filters"].tolist() == ["", "Yes"]
    assert app.number_input(key="find_budget").value == 305

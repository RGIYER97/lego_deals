from contextlib import closing
from time import time

import pytest
from streamlit.testing.v1 import AppTest

import finder
import tracker as t
from deals import D, Offer, Settings

CFG = Settings(zip_code="10001")
NOW = 1800000000
N = "10316"
LOT = Offer(
    id="82",
    market="Brick Owl",
    title="LEGO 10316 Rivendell sealed",
    seller="West",
    condition="Sealed",
    url="https://west.brickowl.com/store/set",
    price=300,
    concerns=["Confirm lot, seller and checkout quote on Brick Owl"],
)


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as db:
        t.save_config(db, CFG)
        t.record(db, N, LOT, "Live", CFG.zip_code, NOW)
        db.commit()
        yield db


def test_quote_changes_deals_and_alerts_but_keeps_raw_price(db):
    assert t.alert_preview(db, CFG, NOW)
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, "150.00")
    entries = t.listings(db, CFG, NOW)
    _, o, result, *_ = entries[0]
    assert o.known_cost == 450 and o.fees is None and o.total is None
    assert not result.qualifies and not t.alert_preview(db, CFG, NOW)
    assert not finder.shortlist(finder.offers(entries, NOW, CFG), CFG, finder.Filters(percent=30))
    assert Offer.model_validate_json(db.execute("SELECT doc FROM offers").fetchone()[0]) == LOT
    assert t.observations(db, N, LOT.condition, NOW, True) == [(NOW, 300)]
    assert not t.observations(db, N, LOT.condition, NOW, False)
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, 0, 0)
    assert t.listings(db, CFG, NOW)[0][1].total == 300
    assert t.alert_preview(db, CFG, NOW)
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, None)
    assert t.listings(db, CFG, NOW)[0][1].shipping is None


@pytest.mark.parametrize(
    "change",
    [
        {"seller": "East"},
        {"price": D(299)},
        {"url": "https://other.brickowl.com"},
        {"condition": "Complete used"},
    ],
)
def test_quote_is_bound_to_original_purchase(db, change):
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, 15, 0)
    t.record(db, N, LOT.model_copy(update=change), "Live", CFG.zip_code, NOW)
    assert t.listings(db, CFG, NOW)[0][1].shipping is None
    with pytest.raises(ValueError):
        t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, 50)


def test_survives_identical_refresh_only_while_fresh_and_same_destination(db):
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, "34.99", 0)
    t.record(db, N, LOT.model_copy(update={"id": "83"}), "Live", CFG.zip_code, NOW)
    assert {o.id: o.total for _, o, *_ in t.listings(db, CFG, NOW)} == {
        "82": D("334.99"),
        "83": None,
    }
    assert t.listings(db, Settings(zip_code="20001"), NOW)[0][1].shipping is None
    assert all(o.shipping is None for _, o, *_ in t.listings(db, CFG, NOW + 6 * t.HOUR))
    with pytest.raises(ValueError):
        t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW + 6 * t.HOUR, 1)
    t.record(db, N, LOT, "Live", CFG.zip_code, NOW + t.DAY - 5)
    assert t.store_quotes(db, CFG, N, NOW + t.DAY - 1)[0][1].total == D("334.99")
    assert t.store_quotes(db, CFG, N, NOW + t.DAY)[0][1].total is None


def test_invalid_and_future_source_charges(db):
    for amount in [-1, "1.234", "NaN"]:
        with pytest.raises(ValueError):
            t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, amount)
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, "8.99", 2)
    t.record(db, N, LOT.model_copy(update={"shipping": D(5)}), "Live", CFG.zip_code, NOW)
    o = t.listings(db, CFG, NOW)[0][1]
    assert o.known_cost == 305 and o.fees is None


def test_save_from_deal_and_remove_from_compare(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        t.record(db, N, LOT, "Live", CFG.zip_code, int(time()))
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.button(key="inspect_10316").click().run()
    assert not app.exception
    next(x for x in app.number_input if x.label == "Brick Owl shipping ($)").set_value(150)
    next(x for x in app.number_input if x.label == "Brick Owl fees ($)").set_value(0)
    next(x for x in app.button if x.label == "Save shipping").click().run()
    assert not app.exception
    with closing(t.connect()) as db:
        assert t.listings(db, CFG)[0][1].total == 450
    app.sidebar.radio[0].set_value("Compare stores").run()
    assert not app.exception
    assert next(x for x in app.number_input if x.label == "Brick Owl shipping ($)").value == 150
    next(x for x in app.button if x.label == "Remove quote").click().run()
    assert not app.exception
    with closing(t.connect()) as db:
        assert t.listings(db, CFG)[0][1].shipping is None


def test_estimate_is_optional_and_replaced_by_actual_shipping(db):
    from deals import StorePreferences

    cfg = Settings(zip_code=CFG.zip_code, stores=StorePreferences(owl_shipping_percent=50))
    t.save_config(db, cfg)
    assert t.settings(db) == cfg
    entries = t.listings(db, cfg, NOW)
    quotes = list(finder.offers(entries, NOW, cfg))
    assert finder.shortlist(quotes, CFG)[0][0].display_cost == 300
    pick = finder.shortlist(quotes, cfg)[0][0]
    assert pick.display_cost == 450 and pick.price == 300 and pick.offer.total is None
    assert not finder.shortlist(quotes, cfg, finder.Filters(percent=30))
    assert not finder.shortlist(quotes, cfg, finder.Filters(shipping_shown=True))
    assert not t.alert_preview(db, cfg, NOW)
    assert not t.notify(db, entries, {}, NOW)
    check = t.watch_progress(entries, {N: None}, {}, NOW, cfg.alerts, stores=cfg.stores)[N]
    assert check.estimated_cost == 450 and check.gap == D("66.68")
    assert cfg.stores.extra(LOT, D(12)) == 150 and cfg.stores.extra(LOT, D(165)) == 165
    assert cfg.stores.extra(LOT.model_copy(update={"market": "eBay"}), D(12)) == 12
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, "4.99")
    o = t.alert_preview(db, cfg, NOW)[0][1]
    assert o.known_cost == D("304.99") and o.total is None and not cfg.stores.extra(o, 0)
    assert not t.alert_preview(
        db,
        cfg.model_copy(update={"alerts": cfg.alerts.model_copy(update={"delivered_only": True})}),
        NOW,
    )
    assert t.notify(db, t.listings(db, cfg, NOW), {}, NOW)


def test_estimate_settings_preview_and_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        t.record(db, N, LOT, "Live", CFG.zip_code, int(time()))
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.sidebar.radio[0].set_value("Settings").run()
    app.number_input(key="owl_percent").set_value(50)
    next(x for x in app.button if x.label == "Preview store changes").click().run()
    assert not app.exception
    assert any("Alert matches 1 → 0" in m.value for m in app.info)
    with closing(t.connect()) as db:
        assert t.settings(db) == CFG
    next(x for x in app.button if x.label == "Save store preferences").click().run()
    assert not app.exception
    with closing(t.connect()) as db:
        assert t.settings(db).stores.owl_shipping_percent == 50


def test_expiring_shipping_alone_cannot_trigger_another_drop(db):
    t.save_owl_quote(db, N, LOT, CFG.zip_code, NOW, 35, 0)
    assert t.notify(db, t.listings(db, CFG, NOW), {}, NOW)
    later = NOW + t.DAY
    t.record(db, N, LOT, "Live", CFG.zip_code, later)
    assert not t.notify(db, t.listings(db, CFG, later), {}, later)
    t.record(db, N, LOT.model_copy(update={"price": D(280)}), "Live", CFG.zip_code, later)
    (message,) = t.notify(db, t.listings(db, CFG, later), {}, later)
    assert "Down $20.00" in message


def test_migrate_existing_alerts(tmp_path):
    import sqlite3

    path = tmp_path / "prior.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE target_hits(number TEXT, condition TEXT, basis TEXT, price TEXT, PRIMARY KEY(number,condition,basis));
        INSERT INTO target_hits VALUES ('10316','Sealed','catalog','310');
        PRAGMA user_version=1;
        """)
    for _ in range(2):
        with closing(t.connect(path)) as db:
            assert tuple(db.execute("SELECT price,owl_item FROM target_hits").fetchone()) == (
                "310",
                None,
            )

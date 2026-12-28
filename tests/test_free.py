from contextlib import closing
from decimal import Decimal
from time import time

from streamlit.testing.v1 import AppTest

import tracker as t


def test_review_report_and_verify_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db:
        cfg = t.Settings(zip_code="10001")
        t.save_config(db, cfg)
        item = t.catalog(db)["10316"].model_copy(update={"verified": False})
        quote = t.Offer(
            market="Brick Owl",
            price=320,
            seller="Example",
            feedback_count=196,
            id="1",
            title="LEGO 10316 Rivendell sealed",
            condition="Sealed",
            url="https://example.brickowl.com/store/set",
        )
        now = int(time())
        with db:
            t.save_item(db, item)
            t.record(db, item.number, quote, "Live", cfg.zip_code, now)
        assert cfg.allowance(item.msrp, quote.price) == Decimal("79.99")
        assert t.discounts(t.listings(db, cfg), [item.number], now, delivered=False, pricing=cfg)
        assert not t.discounts(t.listings(db, cfg), [item.number], now, delivered=True, pricing=cfg)
        with db:
            t.record(
                db,
                item.number,
                quote.model_copy(update={"price": Decimal(400)}),
                "Live",
                cfg.zip_code,
                now,
            )
        assert not t.discounts(
            t.listings(db, cfg), [item.number], now, delivered=False, pricing=cfg
        )
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=30).run()
    app.sidebar.radio[0].set_value("Explore discounts").run()
    assert not app.exception
    assert app.dataframe[0].value.iloc[0]["Room for fees"] == -0.01
    next(b for b in app.main.button if b.label == "Verify this listing").click().run()
    assert not app.exception
    assert app.selectbox[0].value == "10316"
    assert next(b for b in app.selectbox if b.label == "Marketplace").value == "Brick Owl"
    assert next(b for b in app.number_input if b.label == "Price ($)").value == 400
    assert next(b for b in app.number_input if b.label == "Positive feedback (%)").value is None
    next(b for b in app.text_input if "Launch price" in b.label).set_value(
        "https://example.com/news"
    )
    next(b for b in app.checkbox if "I verified" in b.label).check()
    next(b for b in app.main.button if b.label == "Save verified MSRP").click().run()
    assert not app.exception
    with closing(t.connect()) as db:
        assert t.catalog(db)["10316"].verified
        assert not t.listings(db, cfg)[0][2].qualifies


def test_sold_expiration():
    with closing(t.connect(":memory:")) as db:
        db.execute(
            "INSERT INTO benchmarks VALUES(?,?,?,?)",
            ("10316", "Sealed", 100, t.Benchmark(count=12, median=300).model_dump_json()),
        )
        assert t.benchmark(db, "10316", "Sealed", 100 + 6 * t.HOUR - 1)
        assert t.benchmark(db, "10316", "Sealed", 100 + 6 * t.HOUR + 1) is None

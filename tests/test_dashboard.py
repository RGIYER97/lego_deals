from pathlib import Path

from streamlit.testing.v1 import AppTest

import tracker as t


def test_dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    app = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30
    ).run()
    assert not app.exception
    app.toggle[0].set_value(True).run()
    assert not app.exception and app.metric[1].value == "5"
    app.toggle[0].set_value(False).run()
    assert app.metric[1].value == "0"
    for view in ["Price history", "Watchlist", "Alerts", "Browse sets", "Settings"]:
        app.sidebar.radio[0].set_value(view).run()
        assert not app.exception
    app.text_input[0].set_value("10001")
    app.main.button[0].click().run()
    app.sidebar.radio[0].set_value("Check a listing").run()
    assert not app.exception
    app.selectbox[0].set_value("10316").run()
    for field, value in zip(
        app.text_input, ["LEGO 10316 Rivendell sealed", "https://www.ebay.com/itm/123", "Sample"]
    ):
        field.set_value(value)
    values = {
        "Price ($)": 300,
        "Shipping ($)": 10,
        "Mandatory fees ($)": 0,
        "Positive feedback (%)": 99.9,
        "Feedback score": 123,
    }
    for field in app.number_input:
        field.set_value(values[field.label])
    for field in app.checkbox:
        field.check()
    app.main.button[0].click().run()
    assert not app.exception and "$310.00" in app.success[0].value
    app.sidebar.radio[0].set_value("Deals").run()
    assert not app.exception and app.metric[1].value == "1"


def test_decade_catalog(tmp_path, monkeypatch):
    import sources
    from deals import Set

    monkeypatch.setattr(t, "HOME", tmp_path)
    monkeypatch.setenv("BRICKSET_KEY", "example")
    years = list(t.release_years())
    assert len(years) == 10 and years[0] - years[-1] == 9

    def releases(client, year):
        offset = years.index(year)
        yield Set(
            number=str(90000 + offset),
            name="Sample",
            theme="Space",
            year=year,
            pieces=100 + offset,
            msrp=50,
            min_age=5 + offset,
            verified=False,
        )

    monkeypatch.setattr(sources, "brickset", releases)
    app = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30
    ).run()
    app.sidebar.radio[0].set_value("Browse sets").run()
    app.main.button[0].click().run()
    assert not app.exception and len(app.dataframe[0].value) == 18
    app.multiselect[0].set_value(["Space"]).run()
    next(w for w in app.number_input if w.label == "Builder age").set_value(8).run()
    next(w for w in app.selectbox if w.label == "Sort by").set_value("Pieces").run()
    assert app.dataframe[0].value["Pieces"].tolist() == [103, 102, 101, 100]
    next(w for w in app.selectbox if w.label == "Order").set_value("Ascending").run()
    assert app.dataframe[0].value["Age"].tolist() == [5, 6, 7, 8]


def test_schedule():
    import plistlib

    from schedule import definition

    job = plistlib.loads(plistlib.dumps(definition()))
    assert job["StartInterval"] == 14400
    assert job["ProgramArguments"][-1] == "run"


def test_store_comparison_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    db = t.connect()
    t.save_config(db, t.Settings(zip_code="10001"))
    db.close()
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=30).run()
    app.sidebar.radio[0].set_value("Browse sets").run()
    next(w for w in app.selectbox if w.label == "Inspect or watch").set_value("10316").run()
    next(w for w in app.main.button if w.label == "Compare stores").click().run()
    assert app.selectbox[0].value == "10316"
    for label, value in [
        ("Amazon item", 300),
        ("Target item", 310),
        ("Target fees", 0),
        ("Target shipping", 5),
    ]:
        next(w for w in app.number_input if w.label == label + " ($)").set_value(value)
    next(w for w in app.main.button if w.label == "Save prices").click().run()
    assert [m.value for m in app.metric] == ["$300.00", "$315.00"]
    app.sidebar.radio[0].set_value("Price history").run()
    assert [m.value for m in app.metric] == ["$315.00"] * 3
    next(w for w in app.radio if w.label == "Price basis").set_value("Item only").run()
    assert not app.exception and [m.value for m in app.metric] == ["$300.00"] * 3


def test_import_reddit_post_and_filter_by_source(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    db = t.connect()
    t.save_config(db, t.Settings(zip_code="10001"))
    db.close()
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=30).run()
    app.sidebar.radio[0].set_value("Explore discounts").run()
    app.text_input[0].set_value("[US Mercari] LEGO 10316 $285")
    app.text_input[1].set_value("https://www.reddit.com/r/legodeal/comments/abc123/test/")
    next(w for w in app.main.button if w.label == "Import post").click().run()
    assert not app.exception and app.success
    source = next(w for w in app.multiselect if w.label == "Price source")
    source.set_value(["r/legodeal (manual)"]).run()
    assert app.dataframe[0].value["Store"].tolist() == ["Mercari"]
    next(w for w in app.radio if w.label == "Compare against US retail").set_value(
        "Delivered total"
    ).run()
    assert not app.exception and not app.dataframe

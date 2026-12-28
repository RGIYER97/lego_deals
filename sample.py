"""Illustrative offers. Only used in an isolated, in-memory database."""

from time import time

from deals import Benchmark, Offer, Settings
from tracker import DAY, catalog, connect, record, save_config


def preview():
    db = connect(":memory:")
    save_config(db, Settings(zip_code="00000"))
    now = int(time())
    items = catalog(db)
    with db:
        for i, (n, p, s, m) in enumerate(
            [
                ("10316", 309, 15, 395),
                ("10318", 125, 8, 165),
                ("10294", 450, 0, 505),
                ("21338", 120, 12, 140),
                ("75313", 550, 12, None),
                ("21333", 105, None, 143),
                ("42143", 249, 10, 350),
                ("10297", 145, 0, 140),
            ]
        ):
            item = items[n]
            o = Offer(
                id=str(i),
                market="eBay",
                title=f"LEGO {n} {item.name} New Sealed",
                condition="Sealed",
                domestic=True,
                positive=99.8,
                feedback=30 if n == "42143" else 1250,
                price=p,
                shipping=s,
                fees=0,
                seller=f"Demo seller {i + 1}",
                comments_checked=42,
            )
            if m:
                db.execute(
                    "INSERT INTO benchmarks VALUES(?,?,?,?)",
                    (n, "Sealed", now, Benchmark(median=m, count=25).model_dump_json()),
                )
            for days, extra in [(21, 27), (14, 18), (7, 20), (3, 12), (0, 0)]:
                record(
                    db,
                    n,
                    o.model_copy(update={"price": o.price + extra}),
                    "Demo",
                    "00000",
                    now - days * DAY,
                )
    return db

"""Local ownership, overlapping watchlists and explainable catalog recommendations."""

import csv
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from io import StringIO
from math import log, log2
from typing import NamedTuple

from deals import clean


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS owned(number TEXT PRIMARY KEY, quantity INTEGER NOT NULL CHECK(quantity>0), favorite INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS pending_sets(description TEXT, number TEXT, PRIMARY KEY(description,number));
        CREATE TABLE IF NOT EXISTS watch_groups(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS list_members(group_id INTEGER, number TEXT, PRIMARY KEY(group_id,number));
        CREATE TABLE IF NOT EXISTS finder_defaults(id INTEGER PRIMARY KEY, filters BLOB);
        CREATE TABLE IF NOT EXISTS dismissed(number TEXT PRIMARY KEY);
    """)


class Owner(NamedTuple):
    quantity: int
    favorite: bool


def owned(db):
    return {
        n: Owner(q, bool(fav))
        for n, q, fav in db.execute("SELECT number,quantity,favorite FROM owned")
    }


def pending(db):
    candidates = defaultdict(list)
    for description, n in db.execute(
        "SELECT description,number FROM pending_sets ORDER BY description,number"
    ):
        candidates[description].append(n)
    return dict(candidates)


def save_candidates(db, description, numbers):
    with db:
        db.execute("DELETE FROM pending_sets WHERE description=?", (description,))
        db.executemany(
            "INSERT OR IGNORE INTO pending_sets VALUES(?,?)", [(description, n) for n in numbers]
        )


def confirm(db, number):
    db.execute(
        "DELETE FROM pending_sets WHERE description IN (SELECT description FROM pending_sets WHERE number=?)",
        (number,),
    )
    db.execute("DELETE FROM dismissed WHERE number=?", (number,))


def save_owned(db, number, quantity=1, favorite=False):
    if (
        not 1 <= quantity <= 9999
        or not db.execute("SELECT 1 FROM catalog WHERE number=?", (number,)).fetchone()
    ):
        raise ValueError("Choose a catalog set and a quantity from 1 to 9,999.")
    with db:
        db.execute("INSERT OR REPLACE INTO owned VALUES(?,?,?)", (number, quantity, favorite))
        confirm(db, number)


def remove_owned(db, n):
    with db:
        db.execute("DELETE FROM owned WHERE number=?", (n,))


def parse_import(text, items):
    """Accept a list of exact IDs or a CSV with optional quantities and variants."""
    text = text.lstrip("\ufeff").strip()
    if not text:
        return {}, []
    lookup = {i.variant: i.number for i in items.values()}
    lookup.update({n: n for n in items})

    def key(raw):
        return re.sub("[^a-z0-9]", "", raw.lower())

    delim = max(",;\t", key=text.splitlines()[0].count)
    reader = csv.reader(StringIO(text), delimiter=delim)
    headers = [key(h) for h in next(reader)]

    def column(options):
        return next((headers.index(h) for h in options if h in headers), None)

    number = column(("setnumber", "setnum", "number", "setid", "set"))
    quantity = column(("quantity", "qtyowned", "ownedqty", "qty", "count", "owned"))
    variant = column(("numbervariant", "variant"))

    def values():
        if number is None:
            for raw in re.split(r"[,;\s]+", text):
                yield raw, "1"
        else:
            for row in reader:
                if not row:
                    continue
                row = [c.strip() for c in row] + [""] * len(headers)
                raw = row[number]
                if variant is not None and row[variant] and "-" not in raw:
                    raw += "-" + row[variant]
                yield raw, row[quantity] if quantity is not None else "1"

    result = Counter()
    skipped = []
    for raw, qty in values():
        raw = raw.lstrip("#")
        if qty.casefold() in ("0", "no", "false"):
            continue
        if qty.casefold() in ("yes", "true"):
            qty = "1"
        n = lookup.get(raw)
        if not n or not re.fullmatch(r"[0-9]{1,4}", qty) or not 1 <= int(qty) <= 9999 - result[n]:
            skipped.append(raw or "(missing number)")
            continue
        result[n] += int(qty)
    return dict(result), skipped


def import_owned(db, rows):
    # Re-importing the same export is idempotent. Never erase favourites or unlisted sets.
    with db:
        for n, q in rows.items():
            if (
                not 1 <= q <= 9999
                or not db.execute("SELECT 1 FROM catalog WHERE number=?", (n,)).fetchone()
            ):
                raise ValueError("Invalid set number or quantity.")
            db.execute(
                "INSERT INTO owned(number,quantity) VALUES(?,?) ON CONFLICT(number) DO UPDATE SET quantity=excluded.quantity",
                (n, q),
            )
            confirm(db, n)


def groups(db):
    return dict(db.execute("SELECT id,name FROM watch_groups ORDER BY name COLLATE NOCASE"))


def members(db, group_id):
    return {
        n for (n,) in db.execute("SELECT number FROM list_members WHERE group_id=?", (group_id,))
    }


def save_group(db, name, group_id=None):
    with db:
        return _write_group(db, name, group_id)


def _write_group(db, name, group_id=None):
    name = name.strip()
    if not 1 <= len(name) <= 50:
        raise ValueError("Enter a list name of 1 to 50 characters.")
    try:
        if group_id is None:
            return db.execute("INSERT INTO watch_groups(name) VALUES(?)", (name,)).lastrowid
        if not db.execute("UPDATE watch_groups SET name=? WHERE id=?", (name, group_id)).rowcount:
            raise ValueError("List no longer exists.")
        return group_id
    except sqlite3.IntegrityError as exc:
        raise ValueError("That watchlist name already exists.") from exc


def delete_group(db, group_id):
    with db:
        db.execute("DELETE FROM list_members WHERE group_id=?", (group_id,))
        db.execute("DELETE FROM watch_groups WHERE id=?", (group_id,))


def set_members(db, group_id, numbers):
    if group_id not in groups(db):
        raise ValueError("Select an existing watchlist.")
    with db:
        db.execute("DELETE FROM list_members WHERE group_id=?", (group_id,))
        for n in set(numbers):
            if not db.execute("SELECT 1 FROM catalog WHERE number=?", (n,)).fetchone():
                raise ValueError("Unknown catalog number")
            db.execute("INSERT OR IGNORE INTO watch VALUES(?,NULL)", (n,))
            db.execute("INSERT INTO list_members VALUES(?,?)", (group_id, n))


def assign(db, number, ids):
    if (
        not set(ids) <= groups(db).keys()
        or not db.execute("SELECT 1 FROM watch WHERE number=?", (number,)).fetchone()
    ):
        raise ValueError("Save this set to your watchlist first.")
    with db:
        db.execute("DELETE FROM list_members WHERE number=?", (number,))
        db.executemany("INSERT INTO list_members VALUES(?,?)", [(i, number) for i in set(ids)])


def annotate(db, quotes):
    lists = defaultdict(set)
    for i, n in db.execute("SELECT group_id,number FROM list_members"):
        lists[n].add(i)
    existing = owned(db)
    for q in quotes:
        q.list_ids = frozenset(lists[q.item.number])
        q.owned = q.item.number in existing


def dismissed(db):
    return {n for (n,) in db.execute("SELECT number FROM dismissed")}


def dismiss(db, n, hide=True):
    with db:
        db.execute(
            "INSERT OR IGNORE INTO dismissed VALUES(?)"
            if hide
            else "DELETE FROM dismissed WHERE number=?",
            (n,),
        )


@dataclass(frozen=True)
class Suggestion:
    number: str
    score: float
    reason: str
    interest: str


def tokens(item):
    return {
        w
        for w in clean(item.name).split()
        if len(w) > 2
        and not w.isdecimal()
        and w
        not in {
            "the",
            "and",
            "with",
            "for",
            "lego",
            "set",
            "pack",
            "from",
            "kit",
            "build",
            "building",
            "model",
            "edition",
            "series",
        }
    }


# Some subjects span catalog themes, e.g. older flower sets are filed under Icons.
SUBJECTS = {
    "botanicals": r"bouquet|roses?|orchids?|bonsai|chrysanthemum|plum blossom|wildflowers?|succulents|tulips?|sunflowers?|poinsettia|lotus flowers|bamboo",
    "retro gaming": r"game boy|nintendo entertainment system|atari|sega genesis|pac man|arcade machine",
    "football": r"fifa|soccer|football|world cup|lionel messi|ronaldo|mbapp|vinicius",
    "sports cars": r"bugatti|ferrari|lamborghini|porsche|mclaren|koenigsegg|aston martin|corvette|pagani|lotus evija|mercedes amg",
}


def subject(item):
    if item.theme.casefold() == "botanicals":
        return "botanicals"
    name = clean(item.name)
    return next(
        (tag for tag, pattern in SUBJECTS.items() if re.search(r"\b(?:" + pattern + r")\b", name)),
        None,
    )


def recommend(items, profile, exclude=(), pending_sets=None):
    """Candidate generation via shared themes and distinctive name terms, all local."""
    seeds = {n: items[n] for n in profile if n in items}
    # Ambiguous names only indicate a shared subject. Never assume an exact set,
    # size or price, and keep potential matches out of recommendations.
    interests = {}
    possible = set()
    for description, candidates in (pending_sets or {}).items():
        possible.update(candidates)
        topics = {subject(items[n]) for n in candidates if n in items}
        if len(topics) == 1 and None not in topics:
            interests[topics.pop()] = description
    if not seeds and not interests:
        return []
    skip = set(exclude) | seeds.keys() | possible
    names = {n: tokens(item) for n, item in items.items()}
    subjects = {n: subject(item) for n, item in items.items()}
    by_subject = defaultdict(set)
    freq = Counter(word for words in names.values() for word in words)
    themes = defaultdict(set)
    words = defaultdict(set)
    affinity = Counter()
    for n, item in seeds.items():
        if subjects[n]:
            by_subject[subjects[n]].add(n)
        themes[item.theme].add(n)
        affinity[item.theme] += 2 if profile[n].favorite else 1
        for w in names[n]:
            if freq[w] <= max(5, len(items) * 0.08):
                words[w].add(n)
    output = []
    for n, item in items.items():
        if n in skip:
            continue
        related = themes[item.theme] | by_subject[subjects[n]]
        for w in names[n]:
            related.update(words.get(w, ()))
        best = None
        if subjects[n] in interests:
            best = (
                42,
                f"Similar to {interests[subjects[n]]} · {subjects[n]} · exact set pending",
                subjects[n],
            )
        for other in sorted(related):
            seed = seeds[other]
            shared = [
                w
                for w in names[n] & names[other]
                if w in words and w not in {"game", "boy", "world", "cup", "official", "gran"}
            ]
            same = item.theme == seed.theme
            tag = subjects[n] if subjects[n] == subjects[other] else None
            # Icons contains unrelated subjects such as flowers, buildings and cars.
            if same and item.theme == "Icons" and subjects[other] and not tag and not shared:
                continue
            if not (same or tag or shared):
                continue
            subject_score = min(
                40, sum(min(20, 4 * log(1 + len(items) / freq[w])) for w in sorted(shared))
            )
            size = max(0, 1 - abs(log2(item.pieces / seed.pieces)) / 2)
            price = max(0, 1 - abs(log2(float(item.msrp / seed.msrp))) / 2)
            score = (
                subject_score
                + (44 if tag else 0)
                + (12 if tag else 28) * same
                + 16 * size
                + 8 * price
                + 10 * profile[other].favorite
            )
            if not best or score > best[0]:
                detail = [tag] if tag else [item.theme] if same else []
                if shared:
                    detail.append("shared words “" + " ".join(sorted(shared)[:3]) + "”")
                if size >= 0.8:
                    detail.append("similar piece count")
                best = (
                    score,
                    ("Favorite" if profile[other].favorite else "Owned")
                    + f" · {seed.name} (#{other}) · "
                    + ", ".join(detail),
                    subjects[other] or seed.theme,
                )
        if best:
            output.append(
                Suggestion(n, best[0] + min(12, affinity[item.theme] * 3), best[1], best[2])
            )
    return sorted(output, key=lambda x: (-x.score, x.number))


def suggestions(db, items, *, seeds=(), exclude=()):
    """Keep personal alert eligibility consistent with the full recommendation pool."""
    profile = owned(db)
    candidates = pending(db)
    skip = set(exclude) | dismissed(db) | profile.keys()
    for numbers in candidates.values():
        skip.update(numbers)
    if seeds:
        profile = {n: owner for n, owner in profile.items() if n in seeds}
        candidates = {key: nums for key, nums in candidates.items() if key in seeds}
    return recommend(items, profile, skip, candidates)


def add_watch(db, number, group_id=None):
    add_watches(db, [number], group_id)


def add_watches(db, numbers, group_id=None, *, new_name=None):
    """Add a selection atomically, preserving all existing targets and memberships."""
    numbers = list(dict.fromkeys(numbers))
    if not numbers:
        raise ValueError("Choose at least one set.")
    with db:
        if new_name is not None:
            if group_id is not None:
                raise ValueError("Select an existing list or create a new one.")
            group_id = _write_group(db, new_name)
        if group_id is not None and group_id not in groups(db):
            raise ValueError("This list no longer exists.")
        for n in numbers:
            if not db.execute("SELECT 1 FROM catalog WHERE number=?", (n,)).fetchone():
                raise ValueError("Unknown catalog number.")
            db.execute("INSERT OR IGNORE INTO watch VALUES(?,NULL)", (n,))
            if group_id is not None:
                db.execute("INSERT OR IGNORE INTO list_members VALUES(?,?)", (group_id, n))
    return group_id

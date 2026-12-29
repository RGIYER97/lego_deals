"""Streamlit controls for local collections and watchlists."""

import csv
from io import StringIO

import streamlit as st

import collection


def navigate(page):
    st.session_state.navigation = page


def label(items, n):
    return f"{n} · {items[n].name}"


def ownership_editor(db, n, prefix):
    owner = collection.owned(db).get(n)
    key = f"{prefix}_{n}_{owner}"
    a, b = st.columns(2, vertical_alignment="center")
    quantity = a.number_input(
        "Copies owned", 1, 9999, owner.quantity if owner else 1, key="qty" + key
    )
    favorite = b.checkbox(
        "Favorite",
        value=bool(owner and owner.favorite),
        key="fav" + key,
        help="Give similar sets extra weight in For you.",
    )
    with st.container(horizontal=True):
        if st.button(
            "Update collection" if owner else "Add to collection", key="own" + key, type="primary"
        ):
            collection.save_owned(db, n, quantity, favorite)
            st.session_state.ownership_saved = n
            st.rerun()
        if owner and st.button("Remove from collection", key="remove" + key):
            collection.remove_owned(db, n)
            st.rerun()
    if st.session_state.get("ownership_saved") == n:
        st.success(f"Saved #{n} to My collection.")
        del st.session_state["ownership_saved"]


def show_collection(db, items):
    profile = collection.owned(db)
    a, b, c, d = st.columns(4)
    a.metric("Distinct sets", len(profile))
    b.metric("Copies", sum(o.quantity for o in profile.values()))
    c.metric("Pieces", f"{sum(items[n].pieces * o.quantity for n, o in profile.items()):,}")
    d.metric("Favorites", sum(o.favorite for o in profile.values()))
    st.caption(
        "Your collection stays on this device. Favorites influence suggestions. Owned sets are skipped by default in Top picks and alerts."
    )
    if profile:
        st.dataframe(
            [
                {
                    "Set": n,
                    "Name": items[n].name,
                    "Theme": items[n].theme,
                    "Pieces each": items[n].pieces,
                    "Copies": o.quantity,
                    "Favorite": "★" if o.favorite else "",
                }
                for n, o in profile.items()
            ],
            hide_index=True,
            width="stretch",
        )
        data = StringIO()
        writer = csv.writer(data)
        writer.writerow(["SetNumber", "Quantity"])
        writer.writerows((n, o.quantity) for n, o in profile.items())
        with st.container(horizontal=True):
            st.button("Find sets for me", on_click=navigate, args=("For you",))
            st.download_button(
                "Export quantities",
                data.getvalue(),
                "lego-collection.csv",
                "text/csv",
                on_click="ignore",
            )
    candidates = collection.pending(db)
    if candidates:
        st.subheader("Confirm set numbers")
        st.caption(
            "These names match multiple sets. A shared subject can guide suggestions. Only confirmed sets count toward ownership, filters and alerts."
        )
        show = st.checkbox(
            "Compare set photos", help="Loads catalog images from Brickset by set number."
        )
        for description, numbers in candidates.items():
            if show:
                st.text(description)
                for start in range(0, len(numbers), 3):
                    for col, n in zip(st.columns(3), numbers[start : start + 3]):
                        item = items[n]
                        with col.container(border=True):
                            st.image(
                                f"https://images.brickset.com/sets/images/{item.variant}.jpg",
                                width="stretch",
                            )
                            st.text(label(items, n))
                            st.caption(f"{item.year} · {item.pieces:,} pieces")
                            if st.button("I own this set", key=f"confirm_photo_{description}_{n}"):
                                collection.save_owned(db, n)
                                st.rerun()
            a, b, c = st.columns([4, 1, 1], vertical_alignment="bottom")
            selected = a.selectbox(
                description,
                numbers,
                format_func=lambda n: (
                    f"{label(items, n)} · {items[n].year} · {items[n].pieces:,} pieces"
                ),
                index=None,
                placeholder="Choose your set",
                key="pending_" + description,
            )
            if b.button("Confirm", key="confirm_" + description, disabled=not selected):
                collection.save_owned(db, selected)
                st.rerun()
            if c.button("Dismiss", key="skip_" + description):
                collection.save_candidates(db, description, [])
                st.rerun()
    st.subheader("Add or edit a set")
    n = st.selectbox(
        "Set name or number",
        list(profile) + [n for n in items if n not in profile],
        format_func=lambda n: label(items, n),
        index=None,
        placeholder="Search the catalog",
        key="collection_set",
    )
    if n:
        ownership_editor(db, n, "collection")
    with st.expander("Unsure of a set number?"):
        query = st.text_input("Part of a set name", placeholder="Flower Bouquet").strip()
        if query:
            options = [
                n
                for n, item in items.items()
                if query.casefold() in item.name.casefold() and n not in profile
            ]
            if options:
                possibilities = st.multiselect(
                    "Possible matches", options, format_func=lambda n: label(items, n)
                )
                if st.button(
                    "Save for confirmation", disabled=len(possibilities) < 2 or query in candidates
                ):
                    collection.save_candidates(db, query, possibilities)
                    st.rerun()
            else:
                st.caption("No unowned matches in the local catalog.")
    with st.expander("Import set numbers or a CSV", expanded=not profile):
        st.caption(
            "Paste set numbers separated by spaces or commas, or upload a UTF-8 CSV with SetNumber and optional Quantity columns. Only catalog matches can be added."
        )
        text = st.text_area("Set numbers", placeholder="10316, 42143-1")
        file = st.file_uploader("Collection CSV", type="csv")
        try:
            rows, skipped = collection.parse_import(
                file.getvalue().decode("utf-8-sig") if file else text, items
            )
        except (UnicodeError, csv.Error):
            st.error("Could not read the file. Try exporting a UTF-8 CSV.")
            return
        if skipped:
            st.warning(
                f"Skipped {len(skipped)} entries with unknown numbers or invalid quantities."
            )
            st.text(", ".join(skipped[:30]))
        if rows:
            st.dataframe(
                [
                    {
                        "Set": label(items, n),
                        "Current": profile[n].quantity if n in profile else 0,
                        "After import": q,
                    }
                    for n, q in rows.items()
                ],
                hide_index=True,
            )
            st.caption(
                "Repeated numbers add up. Imported quantities replace existing counts. Other sets and favorites stay unchanged."
            )
            if st.button(f"Import {len(rows)} matched sets"):
                collection.import_owned(db, rows)
                st.rerun()


def group_selector(db, label, key, current=None):
    groups = collection.groups(db)
    selected = st.session_state.get(key, current)
    options = [None, *groups]
    if selected not in options:
        options.append(selected)
    return st.selectbox(
        label,
        options,
        index=options.index(selected),
        format_func=lambda i: (
            "Any list" if i is None else groups.get(i, "Removed list · no matches")
        ),
        key=key,
    )


def manage_lists(db, items, rules):
    with st.form("new_list", clear_on_submit=True):
        a, b = st.columns([4, 1], vertical_alignment="bottom")
        name = a.text_input(
            "New watchlist", max_chars=50, placeholder="Gifts, next builds, dream cars…"
        )
        if b.form_submit_button("Create list"):
            try:
                st.session_state.list_view = collection.save_group(db, name)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()
    lists = collection.groups(db)
    if not lists:
        return None
    gid = st.selectbox(
        "Show watchlist",
        [None, *lists],
        format_func=lambda i: lists[i] if i else "All watched sets",
        key="list_view",
    )
    if not gid:
        return None
    members = sorted(collection.members(db, gid))
    with st.expander("Edit watchlist", expanded=not members):
        st.caption(
            "Sets can appear on several lists and share price targets. Removing a set from this list keeps it in All watched sets."
        )
        selected = st.multiselect(
            "Sets in this list",
            list(items),
            default=members,
            format_func=lambda n: label(items, n),
            key=f"members_{gid}_{hash(tuple(members))}",
        )
        if st.button("Save list members", type="primary"):
            collection.set_members(db, gid, selected)
            st.rerun()
        a, b = st.columns([4, 1], vertical_alignment="bottom")
        new = a.text_input("List name", lists[gid], max_chars=50, key=f"rename_{gid}")
        if b.button("Rename"):
            try:
                collection.save_group(db, new, gid)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()
        if gid == rules.group_id:
            st.info("Choose a different list in Alerts before deleting this one.")
        elif st.checkbox(
            "Delete this list and keep the individual watches", key=f"delete_{gid}"
        ) and st.button("Confirm deletion"):
            collection.delete_group(db, gid)
            del st.session_state["list_view"]
            st.rerun()
    return set(members)


def membership_editor(db, n):
    groups = collection.groups(db)
    if not groups:
        return []
    selected = [
        gid
        for (gid,) in db.execute(
            "SELECT group_id FROM list_members WHERE number=? ORDER BY group_id", (n,)
        )
    ]
    return st.multiselect(
        "Watchlists",
        list(groups),
        default=selected,
        format_func=groups.get,
        key=f"watch_groups_{n}_{tuple(selected)}",
    )

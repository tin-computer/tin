"""Tracker files and the circles on them, as the client-work hub reads them.

A tracker is one stream's file from the team's client-work folder: groups of pages, each page a
list of blocks (tables with status columns, process tables, lists people are crossed out of,
trees, charts). Every circle has a key; what people set on the page is a mark under that key and
wins over the file. These functions only read and reshape the parsed file, so the pages and the
API see the same statuses.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from typing import Any

KEY_MAX = 120


def slug(text: Any) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower())
    return re.sub(r"^-|-$", "", out)[:60]


def section_key(page_id: str, title: str) -> str:
    return f"{page_id}:{slug(title)}"


def rollup(statuses: list[str]) -> str:
    """All done is done, any waiting is waiting, none started is open, anything else in progress."""

    s = [x for x in statuses if x and x != "removed"]
    if not s:
        return "none"
    if "red" in s:
        return "red"
    if all(x == "green" for x in s):
        return "green"
    if all(x == "none" for x in s):
        return "none"
    return "yellow"


def merged_of(cells: list[Any]) -> str:
    """Several status columns on one row (Prepared, Deployed) read as one circle."""

    s = [(c.get("status") if isinstance(c, dict) else None) or "none" for c in cells]
    if len(s) == 1:
        return s[0]
    return rollup(s)


def _cell_text(cell: Any) -> str:
    if cell is None:
        return ""
    if isinstance(cell, dict):
        return str(cell.get("text") or "")
    return str(cell)


def _status_columns(block: dict) -> list[int]:
    return [i for i, col in enumerate(block.get("columns") or []) if col.get("kind") == "status"]


def _walk(blocks: list, fn: Callable[[dict], None]) -> None:
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        fn(block)
        if block.get("items") and block.get("type") in ("group", "row"):
            _walk(block["items"], fn)


def each_list_row(tracker: dict, fn: Callable[[dict], None]) -> None:
    """Every row of the lists with cross-out and the process tables."""

    def visit(block: dict) -> None:
        if block.get("type") in ("list", "process"):
            for row in block.get("rows") or []:
                if isinstance(row, dict) and not row.get("group"):
                    fn(row)

    for page in (tracker or {}).get("pages") or []:
        _walk(page.get("blocks"), visit)


def each_circle(tracker: dict, fn: Callable[..., None]) -> None:
    """Every row-level circle with its key: r:<page>:<row> (a status-table row, all its status
    cells), s:<page>:<row>:<stage> (a process stage), i:<page>:<item> (a tree item). Each gets
    `sk`, the key the page sends back. fn(key, get, set, kind, page)."""

    for page in (tracker or {}).get("pages") or []:
        seen: dict[str, int] = {}

        def uniq(key: str, seen=seen) -> str:
            key = key[: KEY_MAX - 4]
            seen[key] = seen.get(key, 0) + 1
            return key if seen[key] == 1 else f"{key}.{seen[key]}"

        def visit(block: dict, page=page, uniq=uniq) -> None:
            kind = block.get("type")
            if kind == "table":
                cols = block.get("columns") or []
                s_idx = _status_columns(block)
                if s_idx and len(s_idx) < len(cols):
                    first = next(i for i, col in enumerate(cols) if col.get("kind") != "status")
                    for n, row in enumerate(block.get("rows") or []):
                        if not isinstance(row, dict) or row.get("group"):
                            continue
                        cells = row.setdefault("cells", [])
                        ident = (
                            slug(row["key"])
                            if row.get("key")
                            else slug(_cell_text(cells[first] if first < len(cells) else None))
                            or f"row-{n + 1}"
                        )
                        key = uniq(f"r:{page['id']}:{ident}")
                        row["sk"] = key

                        def get(row=row, s_idx=s_idx):
                            cells = row.get("cells") or []
                            return merged_of([cells[i] if i < len(cells) else None for i in s_idx])

                        def put(value, row=row, s_idx=s_idx):
                            cells = row.setdefault("cells", [])
                            while len(cells) <= max(s_idx):
                                cells.append(None)
                            for i in s_idx:
                                cell = cells[i]
                                cells[i] = (
                                    {**cell, "status": value}
                                    if isinstance(cell, dict)
                                    else {"status": value}
                                )

                        fn(key, get, put, "row", page)
            elif kind == "process":
                stages = block.get("stages") or []
                for n, row in enumerate(block.get("rows") or []):
                    if not isinstance(row, dict) or row.get("group"):
                        continue
                    cells = row.get("cells") or []
                    ident = (
                        slug(row["key"])
                        if row.get("key")
                        else slug(_cell_text(cells[0] if cells else None)) or f"row-{n + 1}"
                    )
                    row_stages = row.setdefault("stages", [])
                    for i, name in enumerate(stages):
                        while len(row_stages) <= i:
                            row_stages.append({})
                        if not isinstance(row_stages[i], dict):
                            row_stages[i] = {}
                        stage = row_stages[i]
                        key = uniq(f"s:{page['id']}:{ident}:{slug(name) or i + 1}")
                        stage["sk"] = key

                        def put(value, stage=stage):
                            stage["status"] = value

                        fn(
                            key,
                            lambda stage=stage: stage.get("status") or "none",
                            put,
                            "stage",
                            page,
                        )
            elif kind == "tree":
                for branch in block.get("branches") or []:
                    for item in branch.get("items") or []:
                        if not isinstance(item, dict) or not item.get("status"):
                            continue
                        key = uniq(
                            f"i:{page['id']}:{slug(item['key'])}"
                            if item.get("key")
                            else f"i:{page['id']}:{slug(branch.get('title')) or 'branch'}:"
                            f"{slug(item.get('text')) or 'item'}"
                        )
                        item["sk"] = key

                        def put(value, item=item):
                            item["status"] = value

                        fn(key, lambda item=item: item.get("status") or "none", put, "item", page)

        _walk(page.get("blocks"), visit)


def page_items(tracker: dict) -> dict[str, list[dict]]:
    """Each page's circles in page order, as agents read them: a section (a titled group with
    a status) and then the circles inside it, every status-table row, process stage and tree
    item. Each is {"key", "text", "status"} plus "tip" when its status has one. Run it on a
    tracker after apply_marks so the statuses are the ones people see."""

    status: dict[str, str] = {}
    each_circle(tracker, lambda key, get, *_: status.__setitem__(key, get()))
    out: dict[str, list[dict]] = {}
    for page in (tracker or {}).get("pages") or []:
        items: list[dict] = []

        def add(key: str, text: str, state: str, tip: Any, items=items) -> None:
            item = {"key": key, "text": text.strip() or key, "status": state or "none"}
            if tip:
                item["tip"] = str(tip)
            items.append(item)

        def visit(block: dict, page=page) -> None:
            kind = block.get("type")
            if kind == "group" and block.get("title") and block.get("status"):
                add(
                    section_key(page["id"], block["title"]),
                    str(block["title"]),
                    block["status"],
                    block.get("tip"),
                )
            elif kind == "table":
                s_idx = _status_columns(block)
                cols = block.get("columns") or []
                first = next((i for i, c in enumerate(cols) if c.get("kind") != "status"), 0)
                for row in block.get("rows") or []:
                    if not isinstance(row, dict) or not row.get("sk"):
                        continue
                    cells = row.get("cells") or []
                    tips = []
                    for i in s_idx:
                        cell = cells[i] if i < len(cells) else None
                        tip = cell.get("tip") if isinstance(cell, dict) else None
                        if tip and tip not in tips:
                            tips.append(tip)
                    text = _cell_text(cells[first] if first < len(cells) else None)
                    add(
                        row["sk"],
                        text or str(row.get("key") or ""),
                        status.get(row["sk"], "none"),
                        "; ".join(tips),
                    )
            elif kind == "process":
                stages = block.get("stages") or []
                for row in block.get("rows") or []:
                    if not isinstance(row, dict) or row.get("group"):
                        continue
                    cells = row.get("cells") or []
                    name = _cell_text(cells[0] if cells else None) or str(row.get("key") or "")
                    for i, stage in enumerate(row.get("stages") or []):
                        if not isinstance(stage, dict) or not stage.get("sk") or i >= len(stages):
                            continue
                        add(
                            stage["sk"],
                            f"{name}: {stages[i]}",
                            status.get(stage["sk"], "none"),
                            stage.get("tip"),
                        )
            elif kind == "tree":
                for branch in block.get("branches") or []:
                    for item in branch.get("items") or []:
                        if isinstance(item, dict) and item.get("sk"):
                            add(
                                item["sk"],
                                str(item.get("text") or item.get("key") or ""),
                                status.get(item["sk"], "none"),
                                item.get("tip"),
                            )

        _walk(page.get("blocks"), visit)
        out[page.get("id")] = items
    return out


def page_rollup(blocks: list) -> str | None:
    """What a page's circles add up to: groups with their own status and status-table rows."""

    out: list[str] = []
    found = False

    def walk(items: list) -> None:
        nonlocal found
        for block in items or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "group" and block.get("status"):
                found = True
                out.append(block["status"])
                continue
            if block.get("type") == "table":
                s_idx = _status_columns(block)
                if s_idx:
                    found = True
                    for row in block.get("rows") or []:
                        if isinstance(row, dict) and not row.get("group"):
                            cells = row.get("cells") or []
                            out.append(
                                merged_of([cells[i] if i < len(cells) else None for i in s_idx])
                            )
            if block.get("items") and block.get("type") in ("group", "row"):
                walk(block["items"])

    walk(blocks)
    return rollup(out or ["none"]) if found else None


def apply_marks(tracker: dict, stream: str, marks: dict[str, dict]) -> dict:
    """The file's statuses with the newest mark on each circle on top (changes `tracker`).

    marks maps "<stream>|<key>" to {"v": status, "at": order}. A page's own circle is its mark or
    its file status; when a row or section on the page was set after that, the page shows what
    its rows add up to instead, so the overview follows the rows.
    """

    def kept(key: str) -> dict | None:
        return marks.get(f"{stream}|{key}")

    def crossed(row: dict) -> None:
        if row.get("key"):
            mark = kept(f"x:{row['key']}")
            if mark:
                row["crossed"] = mark["v"] == "closed"

    each_list_row(tracker, crossed)
    row_at: dict[str, int] = {}

    def circle(key, get, put, kind, page) -> None:
        mark = kept(key)
        if not mark:
            return
        if mark["v"] != get():
            put(mark["v"])
        if kind == "row":
            row_at[page["id"]] = max(row_at.get(page["id"], 0), mark["at"])

    each_circle(tracker, circle)
    for page in tracker.get("pages") or []:
        at = row_at.get(page["id"], 0)

        def section(block: dict, page=page) -> None:
            nonlocal at
            if block.get("type") == "group" and block.get("title") and block.get("status"):
                block["key"] = section_key(page["id"], block["title"])
                mark = kept(block["key"])
                if mark:
                    block["status"] = mark["v"]
                    at = max(at, mark["at"])

        _walk(page.get("blocks"), section)
        own = kept(page["id"])
        roll = page_rollup(page.get("blocks")) if at > (own["at"] if own else 0) else None
        page["status"] = roll or (own["v"] if own else page.get("status") or "none")
    return tracker


def _is_weeks(group: dict) -> bool:
    return bool(re.match(r"^weeks?$", str(group.get("name") or ""), re.IGNORECASE))


def summary(tracker: dict) -> dict:
    """What the overview shows for one tracker: its step groups, each page a row. Weeks live on
    the weekly page, not in a stream."""

    by_id = {page.get("id"): page for page in tracker.get("pages") or []}
    groups_in = tracker.get("groups") or [
        {"name": "", "pages": [page.get("id") for page in tracker.get("pages") or []]}
    ]
    groups = []
    for group in groups_in:
        pages = [by_id[pid] for pid in group.get("pages") or [] if pid in by_id]
        if not pages or _is_weeks(group):
            continue
        rows = [
            {
                "key": page["id"],
                "page": page["id"],
                "title": page.get("title") or page["id"],
                "status": page.get("status") or "none",
                "tip": page.get("tip") or "",
            }
            for page in pages
        ]
        groups.append(
            {
                "name": group.get("name") or "",
                "kind": "steps",
                "status": rollup([row["status"] for row in rows]),
                "rows": rows,
            }
        )
    return {
        "title": tracker.get("title") or "",
        "updated": tracker.get("updated") or "",
        "groups": groups,
    }


def step_label(tracker: dict | None, key: str) -> str | None:
    """How a circle reads in the log: "<page>: <item>", the page's title for a page's own
    circle, or None when the tracker has no such circle."""

    if not tracker:
        return None
    tracker = copy.deepcopy(tracker)
    titles = {
        page.get("id"): str(page.get("title") or page.get("id"))
        for page in tracker.get("pages") or []
    }
    if key in titles:
        return titles[key]
    for page_id, items in page_items(tracker).items():
        for item in items:
            if item["key"] == key:
                return f"{titles.get(page_id, page_id)}: {item['text']}"
    return None


def file_status(tracker: dict | None, key: str) -> str | None:
    """The file's own status of one circle, or None when the tracker has no such circle."""

    if not tracker:
        return None
    found: list[str] = []
    if re.match(r"^[rsi]:", key):
        each_circle(tracker, lambda k, get, *_: found.append(get()) if k == key else None)
        return found[0] if found else None
    if key.startswith("x:"):
        each_list_row(
            tracker,
            lambda row: (
                found.append("closed" if row.get("crossed") else "none")
                if row.get("key") and f"x:{row['key']}" == key
                else None
            ),
        )
        return found[0] if found else None
    for page in tracker.get("pages") or []:
        if page.get("id") == key:
            return page.get("status") or "none"

        def visit(block: dict, page=page) -> None:
            if (
                block.get("type") == "group"
                and block.get("title")
                and block.get("status")
                and section_key(page["id"], block["title"]) == key
            ):
                found.append(block["status"])

        _walk(page.get("blocks"), visit)
        if found:
            return found[0]
    return None


def has_export_file(tracker: dict | None, name: str) -> bool:
    """Whether a block of this tracker names exports/<name>.csv."""

    hits: list[bool] = []
    for page in (tracker or {}).get("pages") or []:
        _walk(page.get("blocks"), lambda block: hits.append(block.get("exportFile") == name))
    return any(hits)

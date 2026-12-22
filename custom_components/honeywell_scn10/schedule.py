"""Readable summary of the controller's weekly programme."""

from __future__ import annotations

from typing import Any

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _minutes(hhmm: str) -> int:
    h, _, m = hhmm.partition(":")
    return int(h) * 60 + int(m)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def day_blocks(slots: list[dict[str, str] | None]) -> list[tuple[str, str, str]]:
    """One day's slots as (from, to, level) covering 00:00-24:00.

    Slot type H is comfort hi, L comfort lo; time outside every slot runs at
    the night level. The integration keeps hi and lo equal, so both read as
    "comfort".
    """
    marks: list[tuple[int, int, str]] = []
    for slot in slots:
        if slot:
            marks.append((_minutes(slot["from"]), _minutes(slot["to"]), "comfort"))
    marks.sort()
    out: list[tuple[int, int, str]] = []
    cursor = 0
    for start, end, level in marks:
        if start > cursor:
            out.append((cursor, start, "night"))
        out.append((max(start, cursor), end, level))
        cursor = max(cursor, end)
    if cursor < 24 * 60:
        out.append((cursor, 24 * 60, "night"))
    merged: list[tuple[int, int, str]] = []
    for block in out:
        if block[1] <= block[0]:
            continue
        if merged and merged[-1][2] == block[2] and merged[-1][1] == block[0]:
            merged[-1] = (merged[-1][0], block[1], block[2])
        else:
            merged.append(block)
    return [(_hhmm(a), _hhmm(b), lvl) for a, b, lvl in merged]


def summarize(switching: list[dict[str, str] | None]) -> tuple[str | None, dict[str, Any]]:
    """("Every day: comfort all day", {"Mon": "comfort 00:00-24:00", ...})."""
    if not switching or len(switching) % 7:
        return None, {}
    per = len(switching) // 7
    texts: list[str] = []
    for d in range(7):
        blocks = day_blocks(switching[d * per:(d + 1) * per])
        if len(blocks) == 1:
            texts.append(f"{blocks[0][2]} all day")
        else:
            texts.append(", ".join(f"{lvl} {a}-{b}" for a, b, lvl in blocks))
    detail = dict(zip(DAYS, texts))
    groups: list[tuple[list[str], str]] = []
    for day, text in detail.items():
        if groups and groups[-1][1] == text:
            groups[-1][0].append(day)
        else:
            groups.append(([day], text))
    if len(groups) == 1:
        return f"Every day: {texts[0]}", detail
    parts = [f"{g[0][0]}-{g[0][-1]}: {g[1]}" if len(g[0]) > 1 else f"{g[0][0]}: {g[1]}" for g in groups]
    return "; ".join(parts), detail

"""Small Hebrew text helpers."""

from __future__ import annotations


def to(name: str) -> str:
    """"ל" before a name: "לדנה", but "ל-Omer" / "ל-+97250..." before a name that is not written in Hebrew."""
    return _prefixed("ל", name)


def frm(name: str) -> str:
    """"מ" before a name: "מדנה", "מ-Omer"."""
    return _prefixed("מ", name)


def _prefixed(p: str, name: str) -> str:
    name = (name or "").strip()
    if not name:
        return p
    return p + ("" if "\u0590" <= name[0] <= "\u05ff" else "-") + name

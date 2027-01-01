"""Captions that tell apart books listed under one title and author, for the Queue's copies and parts."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from colophon.core.models import BookUnit
from colophon.core.part_order import natural_key


def _distinct_ends(folders: Sequence[Path]) -> list[str]:
    """The shortest end of each path that no other one shares."""
    for depth in range(1, max(len(f.parts) for f in folders) + 1):
        ends = ["/".join(f.parts[-depth:]) for f in folders]
        if len(set(ends)) == len(ends):
            return ends
    return [str(f) for f in folders]


def _files(book: BookUnit) -> str:
    names = sorted((sf.path.name for sf in book.source_files), key=natural_key)
    if not names:
        return "No files"
    if len(names) == 1:
        return f"1 file: {names[0]}"
    return f"{len(names)} files: {names[0]} to {names[-1]}"


def repeat_notes(books: Sequence[BookUnit]) -> list[str]:
    """One caption per book: its folder, or its files when the books share a folder."""
    folders = [b.source_folder for b in books]
    if len(set(folders)) < len(folders):
        return [_files(b) for b in books]
    return [f"In {end}" for end in _distinct_ends(folders)]

"""The caption that tells apart two rows with the same title and author."""

from pathlib import Path

from colophon.core.models import BookUnit, SourceFile
from colophon.ui.repeat_notes import repeat_notes


def _book(folder: str, *stems: str) -> BookUnit:
    book = BookUnit.new(source_folder=Path(folder))
    book.source_files = [SourceFile(path=Path(folder) / f"{s}.mp3", size=1, duration_seconds=1.0, ext="mp3")
                         for s in stems]
    return book


def test_copies_are_told_apart_by_folder():
    assert repeat_notes([_book("/l/Dune"), _book("/l/Dune (old)")]) == ["In Dune", "In Dune (old)"]


def test_folders_with_the_same_name_show_enough_of_the_path_to_differ():
    assert repeat_notes([_book("/l/Herbert/Dune"), _book("/l/Backup/Herbert/Dune")]) == [
        "In l/Herbert/Dune", "In Backup/Herbert/Dune"]


def test_parts_in_one_folder_are_told_apart_by_their_files():
    assert repeat_notes([_book("/l/Dune", "d10", "d2", "d1"), _book("/l/Dune", "d11")]) == [
        "3 files: d1.mp3 to d10.mp3", "1 file: d11.mp3"]


def test_a_book_without_files_still_has_a_note():
    assert repeat_notes([_book("/l/Dune"), _book("/l/Dune", "d1")]) == ["No files", "1 file: d1.mp3"]


def test_two_files_in_one_folder_and_a_copy_elsewhere_show_folder_and_file():
    assert repeat_notes([
        _book("/l/Dune", "Dune"), _book("/l/Dune", "Dune full"), _book("/l/Backup/Dune", "Dune"),
    ]) == ["In l/Dune, 1 file: Dune.mp3", "In l/Dune, 1 file: Dune full.mp3",
           "In Backup/Dune, 1 file: Dune.mp3"]

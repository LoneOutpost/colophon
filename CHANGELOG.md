# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project aims
to follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Books whose title looks wrong are held for review instead of showing as
  Identified: a title that is cut off, that is the author's name, or that is only
  a series name or position. The title in the folder's name is offered as a fix.
- A matched source that adds an author the book's tags, folder and file names do
  not mention is flagged, with a one-click fix that keeps the other authors.
  Dismissing either warning returns the book to its previous state.

- The Queue lists books that appear more than once. It separates copies (identical
  files, the same length, different lengths or different narrators) from one book
  that was split into parts, which can be combined from there.
- A title that starts with a ripper's file code is flagged when the folder has the
  clean title.

### Changed

- The Queue groups loose chapter files by folder, and lists a book with a wrong
  title once instead of also listing that its folder disagrees.
- Books whose files differ in audio quality moved from the Queue to their own
  "Check audio quality" list.

### Fixed

- Correcting a matched title or author by hand no longer lowers the identity
  score.
- Match scoring no longer treats a different volume of a series as agreement, so
  "Book 1" is not matched to "Book 2" when a preferred source only has the latter.
- Match scoring recognizes the same book written differently: "Stand, The",
  "King, Stephen", a generic subtitle such as "A Novel", and a subtitle stored in
  a separate field.
- A metadata source that is down or rate limited is reported as unavailable
  instead of "no match". Books left undecided by an outage are not changed and
  are offered again on the next match run. A source that fails three times in a
  row is skipped for the rest of the run.

### Security

- A file or folder name containing a quote can no longer inject JavaScript into
  the Library page through a button or checkbox label.

## [0.1.0] - 2026-07-11

First tagged release.

### Added

- Scanning of local audiobook folders, reading embedded tags, a `metadata.json`
  sidecar when present, and hints from folder and file names, reconciled into one
  candidate record per book with per-field provenance.
- Identification against Audnexus, OpenLibrary, Google Books, and Internet
  Archive, plus any providers exposed by a configured abs-agg instance, with a
  confidence score that routes each book to Ready or Unsure.
- A web interface with Library, Manage, Stats, Graph, and Settings views, and a
  contextual Acquire view. Books can be reviewed by author and series, compared
  against candidate matches, edited or remapped field by field, and marked ready.
  Every change is written back to the source `metadata.json` and can be undone.
- Encoding of ready books into a single verified, chaptered M4B, filed into a
  LazyLibrarian-derived path. Original files are deleted only after a verified
  encode and an explicit confirmation.
- An optional AudiobookShelf rescan triggered after organizing, and read-only
  LazyLibrarian status lookups.
- First-run configuration written to the XDG config directory, editable from the
  Settings page, covering scan paths, the library root, naming patterns, the
  review threshold, the transcode bitrate, and integration credentials.

[Unreleased]: https://github.com/LoneOutpost/colophon/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/LoneOutpost/colophon/releases/tag/v0.1.0

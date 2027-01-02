# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project aims
to follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- The Library works in small windows and at high zoom: below 1024 pixels it shows
  one pane at a time, with a switcher for Browse, Books and Details.
- A "Skip to books" link, page headings, and names for every checkbox and icon
  button on the Library, Manage and Settings pages, for keyboard and
  screen-reader use.
- Books whose title looks wrong are held for review instead of showing as
  Identified: a title that is cut off, that is the author's name, or that is only
  a series name or position. The title in the folder's name is offered as a fix.
- A matched source that adds an author the book's tags, folder and file names do
  not mention is flagged, with a one-click fix that keeps the other authors.
  Dismissing either warning returns the book to its previous state.
- The Queue lists books that appear more than once. It separates copies (identical
  files, the same length, different lengths or different narrators) from one book
  that was split into parts, which can be combined from there.
- A "Check edition" list shows books whose length is more than 5% off the edition their
  Audible ID names, which can mean the ID belongs to another recording. Each can be given
  another edition or kept. Lengths are looked up on Audnexus when you ask for them.
- A title that starts with a ripper's file code is flagged when the folder has the
  clean title.
- The Manage page lists author, narrator and series names that are probably one name
  written two ways. Each pair can be merged into either name or kept separate, and
  a series merge says first if two books would end up with the same number.

### Changed

- The Books list shows about twice as many books in the same window. The filters
  open from a "Filters" button that counts how many are active, and sorting is a
  menu beside it.
- A book row shows its first genre and a count of the rest.
- A book's warnings look the same on the Details and At a Glance tabs. The button
  that fixes one says what it will do, such as "Remove Don Punchatz" or
  "Use folder title", and "Acknowledge" is now "Dismiss".
- The warning icon in the Books list says what is wrong with the book.
- A Queue group's buttons sit on their own line under its heading, where keyboard
  and screen-reader users can reach them. Opened copies show their folders and
  opened parts show their files, so two rows with the same title can be told apart.
- Each book under "Check audio quality" says what differs between its files.
- Moving through the Books list with J, K or the arrow keys moves the browser's own
  focus, so screen readers announce each book. Tab reaches book titles too, and
  focus stays in place when an action such as "Keep both" updates the list.
- A note under a book in the lists that need a decision wraps instead of being cut
  off, and the "Check edition" buttons belong to their book's row.
- Selecting a book with Space no longer scrolls the list back to the top, and
  pressing Enter or Space on a Queue heading no longer also acts on a book.
- Escape closes a dialog when nothing in it has changed. It stays open when
  there are edits, a running job, or results that have not been applied.
- The Queue groups loose chapter files by folder, and lists a book with a wrong
  title once instead of also listing that its folder disagrees.
- Books whose files differ in audio quality moved from the Queue to their own
  "Check audio quality" list.

### Fixed

- Screen readers announce which dialog has opened, which folder or group a header
  expands, and what each field in the chapter editor is for. Buttons on a folder in
  the graph's Tree view are no longer inside another button.
- Top entries on the Stats page, the graph's legend and covers found by a search can
  be used from the keyboard, and keyboard focus has a clear outline.
- Screen readers skip cover pictures, which were announced without a name.
- Orange and red text is readable in dark mode, and the page links fit a window 320
  pixels wide.
- The help for the filter syntax and for the graph's badges opens from a button, so it
  can be read with the keyboard or on a touch screen. It used to show only on hover.
- Folders in the graph's Tree view line up with the others at their level, and their
  buttons are all at the right-hand edge. On a phone their details wrap and no longer
  run under the buttons.
- Saving a book in Details updates the counts in the bottom bar.
- A book leaves the Queue once its title or author is set to what a warning suggested,
  typed or with the button. A second warning about the same value used to keep it there.
- A narrator credit in an author tag ("Linda Fairstein--Narr: Allison Janney") is no
  longer reported as a different author.
- The fix for a title cut off after an opening bracket keeps the title's own wording, so
  "The Song of the Quarkbeast (Un" does not lose its "The".
- The notifications after Normalize and Match appear, and their Undo button works.
- Using a folder's author from a warning saves each person separately and without a leading
  "By": "Arthur Clarke & Stephen Baxter" was saved as one name. The button shows what will
  be saved.
- Undo refreshes the book open in Details. It kept showing the undone values, and saving
  another field wrote them back. Text you typed but did not save is kept.
- Undo restores where a value came from and re-checks the book, so a warning that the
  edit settled comes back. Edits made before this version restore the value only.
- Notification messages meet the 4.5:1 text contrast requirement. The orange and
  blue ones were hard to read.
- The outlined badges and problem icons in a book's details, and the field badges in
  the Parse dialogs, are readable in dark mode.
- Merging many names at once on the Manage page keeps the Merge and Cancel buttons
  in view. The names scroll in their own area.
- Removing an author that only the matched source lists keeps the other authors
  separate. With two or more left, they were saved as one name.
- Status badges, tabs, captions and destructive buttons meet the 4.5:1 text
  contrast requirement in light and dark mode.
- An unknown view in a `/graph` link opens the default view instead of a blank
  page.
- Correcting a matched title or author by hand no longer lowers the identity
  score.
- An encoded book must match the length of its source files to within 2 seconds plus
  a tenth of a second per file before the originals can be deleted. The limit was 5%,
  about two hours of a 41-hour book. A book with a file whose length can't be read is
  not encoded.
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

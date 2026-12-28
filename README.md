# filemanager

A terminal app for finding and cleaning up duplicate files. You register folders as **sources**, index them, and the app shows which files exist more than once and how much space they waste. You can then delete the extra copies one by one, without leaving the terminal.

Built with [Textual](https://textual.textualize.io/).

## Features

- **Sources**: register any folder under a name. Type the path or pick it in a folder browser.
- **Background indexing**: files are hashed in a background thread with a live progress bar, so the UI keeps responding. Several sources can be indexed at once.
- **Text recognition**: text in images is read with [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) while indexing and stored with the file. Can be turned off per source.
- **PDF text**: text in PDF files is extracted with [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) while indexing and stored with the file.
- **Full text search**: search the text of the PDFs and images in a source while typing, with highlighted matches.
- **Duplicate detection**: files count as duplicates when they have the same size and SHA-256 hash.
- **Space overview**: duplicate groups are sorted by wasted space, with totals for groups, duplicate files and space that could be freed.
- **Safe deletion**: every delete has to be confirmed in a dialog, and *Cancel* has focus by default.

## Requirements

- Python 3.13 or newer
- [uv](https://docs.astral.sh/uv/)

## Getting started

```sh
uv sync
uv run filemanager
```

`uv run python -m filemanager.ui` works as well.

To install the `filemanager` command for your user, so you can start it from anywhere:

```sh
uv tool install .
filemanager
```

The index is stored in a SQLite file called `database.db` in the **current working directory**. It is created on first start. If you start the app from a different directory, you get a different (empty) index.

## Usage

1. Press `a` to add a source. Give it a name, choose the folder to index and whether to read text in its images (OCR).
2. Select the source in the table and press `i` to index it. The progress appears at the bottom of the screen.
3. Press `d` to open the duplicates of the selected source.
4. In the duplicates view, move to a file and press `x` (or `Del`) to delete it. Confirm with `y`.
5. Press `s` to search the text of the files in the selected source. Press `Enter` on a result to show it in your file manager.

### Key bindings

**Sources (main screen)**

| Key | Action |
| --- | --- |
| `a` | Add a source |
| `i` | Index or re-index the selected source |
| `d` | Show duplicates in the selected source |
| `s` / `/` | Search the text of the files in the selected source |
| `o` | Turn OCR on or off for the selected source |
| `r` | Reset the index of the selected source |
| `x` / `Del` | Delete the selected source from the index |
| `q` | Quit |

**Duplicates**

| Key | Action |
| --- | --- |
| `x` / `Del` | Delete the selected file |
| `Esc` | Back to the sources |

**Search**

| Key | Action |
| --- | --- |
| `↓` / `Enter` | Move from the search bar to the results |
| `Enter` / click | Show the selected file in the file manager |
| `Esc` | Back to the sources |

**Delete confirmation**

| Key | Action |
| --- | --- |
| `y` | Delete |
| `n` / `Esc` | Cancel |

## How it works

- Indexing walks the source folder recursively and stores each file's path, size and SHA-256 hash.
- Files are hashed in parallel on all CPU cores. Reading text from images and PDFs still happens one file at a time.
- Images (BMP, JPEG, PNG, TIFF, WebP) are also searched for text, unless OCR is turned off for the source. Changing the setting only affects images indexed afterwards. The OCR models are downloaded the first time an image is indexed. Large photos can take many seconds each.
- Text is also extracted from PDFs, regardless of the OCR setting. Scanned PDFs without a text layer are stored without text.
- The search uses SQLite's [FTS5](https://www.sqlite.org/fts5.html). A file has to contain all searched words. Words also match longer words that start with them (`rech` finds `Rechnung`), but not ones that only contain them. Case and accents are ignored, and `"quoted phrases"` have to match exactly. The best 100 matches are shown.
- Files larger than **100 MiB** are skipped.
- Re-indexing a source adds files whose path is not in the index yet and removes files that no longer exist on disk. Moved or renamed files are removed under their old path and added under the new one. Files whose content was changed outside the app are not noticed.
- If the source folder itself is missing, for example because a drive is not connected, indexing fails and the index is kept.
- Duplicates are only searched **within one source**, not across sources.
- Resetting a source removes all of its files from the index, but keeps the source and its settings. Indexing it again then picks up changed files and extracts all text from scratch.
- Deleting a source removes it and its files from the index only. The files on disk are kept.
- Deleting a file removes it from disk **and** from the index. This cannot be undone.

The database has two tables, plus the search index `files_fts`, which triggers keep in sync with `files`:

| Table | Columns |
| --- | --- |
| `sources` | `id`, `name`, `path`, `ocr_enabled` |
| `files` | `id`, `source_id`, `path`, `size_bytes`, `hash`, `text_content` (optional) |

## Project structure

```
src/filemanager/
├── entities.py   # File and Source dataclasses
├── database.py   # SQLite schema and queries
├── crawler.py    # Walks a source, hashes its files and reads text from images and PDFs
├── ocr.py        # Reads text from images with PaddleOCR
├── pdf.py        # Extracts text from PDFs with pypdfium2
├── search.py     # Parses search input, builds text snippets
├── tasks.py      # Finds duplicate groups, deletes files
└── ui.py         # Textual app: screens, dialogs, widgets
```

## Development

Type checking uses pyright in strict mode:

```sh
uv run pyright
```

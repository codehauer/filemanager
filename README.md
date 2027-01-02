# filemanager

A terminal and web app for finding and cleaning up duplicate files. You register folders as **sources**, index them, and the app shows which files exist more than once and how much space they waste. You can then delete the extra copies one by one, without leaving the app.

The terminal app is built with [Textual](https://textual.textualize.io/), the web app with [FastAPI](https://fastapi.tiangolo.com/), [React](https://react.dev/), [TanStack](https://tanstack.com/) and [Astryx](https://astryx.atmeta.com/).

## Features

- **Two interfaces**: a terminal app for the keyboard and a web app for the mouse, with the same features, except for the preview, and the same index.
- **Sources**: register any folder under a name. Type the path or pick it in a folder browser.
- **File browser**: go through all files and folders of a source, whether they are indexed or not, and delete the ones you do not need. View files in the file manager of your system, or download them from remote drives.
- **Preview**: look at images, read PDFs and text files, and play videos and audio right in the web app: in the file browser, the duplicates, when comparing and in the search results.
- **Remote drives**: add a folder on a [Hetzner Storage Box](https://www.hetzner.com/storage/storage-box/) or another SSH server, or on a [Hetzner Storage Share](https://www.hetzner.com/storage/storage-share/) or another Nextcloud as a source. The server hashes the files itself, so they are not downloaded.
- **Background indexing**: files are hashed in a background thread with a live progress bar, so the UI keeps responding. Several sources can be indexed at once.
- **Text recognition**: text in images is read with [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) while indexing and stored with the file. Optional, and can be turned off per source.
- **PDF text**: text in PDF files is extracted with [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) while indexing and stored with the file.
- **Full text search**: search the text of the PDFs and images in a source while typing, with highlighted matches.
- **Duplicate detection**: files count as duplicates when they have the same size and SHA-256 hash.
- **Cross source deduplication**: compare two sources to find files that exist in both, and choose for each file, or for all at once, which source keeps its copy.
- **Identical folders**: find whole folders that have an identical copy, within one source or across two, and delete them at once.
- **Statistics**: see how many pictures, videos, PDFs, text documents and other file types a source has, and how much space they take.
- **Development folder cleanup**: find folders like `.venv`, `node_modules` and `.git` in a source and delete them all at once.
- **Empty folder cleanup**: find folders that contain no files, not even in their subfolders, and delete them all at once.
- **DVD conversion**: convert DVD rips (folders with a `VIDEO_TS` folder) to mp4 files and delete the originals.
- **Phone notifications**: get a push notification through [ntfy](https://ntfy.sh) when indexing finishes.
- **Bulk deletion**: select copies in several duplicate groups and delete them together. If every copy in a group is selected, you are warned and have to agree to it explicitly. A progress bar shows how many files are done.
- **Space overview**: duplicate groups are sorted by wasted space, with totals for groups, duplicate files and space that could be freed. A bar compares the size now with the size without duplicates.
- **Login**: protect the web app with a password, so that it can run on a server.
- **Safe deletion**: every delete has to be confirmed in a dialog, and *Cancel* has focus by default.

## Requirements

- Python 3.13 or newer
- [uv](https://docs.astral.sh/uv/)
- [HandBrakeCLI](https://handbrake.fr/downloads2.php), only for converting DVDs
- [Node.js](https://nodejs.org/) 24 or newer, only for building the web app

## Getting started

```sh
uv sync --extra ocr
uv run filemanager
```

The `ocr` extra installs PaddleOCR, which reads text in images. It is large, so leave out `--extra ocr` if you do not need it. Everything else works without it, including reading text in PDFs.

`uv run python -m filemanager.ui` works as well.

### Web app

Build the pages once, and again after changing something in `web/`:

```sh
npm --prefix web install
npm --prefix web run build
```

Then start the server, which opens the app in your browser:

```sh
uv run filemanager --web
```

`uv run filemanager-web` does the same.

Use `--host` and `--port` to change the address and port that the server is bound to (default: `127.0.0.1` and 8765), and `--no-browser` to only start the server. `Ctrl+C` quits it. Indexing and converting continue when the browser is closed, but not when the server is quit.

By default, the server can only be reached from your own computer, and requests from other websites are refused. Without a password, other users who are logged in on the same computer can use it too while it is running.

You can also set the address and port with the environment variables `FILEMANAGER_HOST` and `FILEMANAGER_PORT`, and `--domain` (see below) with `FILEMANAGER_DOMAIN`. The arguments take precedence over them.

#### Password

```sh
uv run filemanager --set-password
```

From then on, the web app asks for this password. There is one password for the whole app, not one for each person. Everyone who knows it can use everything in the app, including adding any folder that the user running the server can access, and deleting files.

Browsers stay logged in for 7 days, also when the server is restarted. Setting the password again changes it and logs out all browsers, even while the server is running. `--remove-password` removes it. In scripts, the password can be passed on the standard input. The terminal app never asks for it.

After 10 wrong passwords from one address, the login is blocked for it for up to 15 minutes.

#### Other devices in your network

Without a password, the server refuses to start if other computers could reach it. With one, bind it to all networks, or to one address of your computer:

```sh
uv run filemanager --web --host 0.0.0.0 --port 9000
```

Then open `http://<IP address or name of your computer>:9000` on the other device. Only do this in a network that you trust, because everything is sent unencrypted, including the password. Your firewall may have to allow the port.

#### On a server

On the internet, the web app needs a proxy in front of it that adds HTTPS. Keep the web app bound to `127.0.0.1`, so that it can only be reached through the proxy, and tell it your domain:

```sh
filemanager --set-password
filemanager --web --no-browser --domain files.example.com
```

Run both as the same user, since each user has their own index and password. It should not be `root`, but a user that can only access the files that the app is meant for.

With [Caddy](https://caddyserver.com/), which gets the certificate by itself, this is the whole `Caddyfile`:

```
files.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

With nginx, add this to the `server` block that has your certificate:

```nginx
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 1h;  # Deleting many files can take long.
}
```

The `X-Forwarded-For` header matters: without it, all visitors look like one, and somebody guessing passwords would block the login for you too. It is only trusted from `127.0.0.1`. If the proxy has another address, for example in a container, set the environment variable `FORWARDED_ALLOW_IPS` to it.

### Installing

To install the `filemanager` and `filemanager-web` commands for your user, so you can start them from anywhere, build the web app first and then run:

```sh
uv tool install ".[ocr]"
```

Use `uv tool install .` to install it without OCR.

The index is stored in a SQLite file, `~/.local/share/filemanager/database.db`. It is created on first start, and both apps use it no matter which directory you start them from.

Earlier versions stored `database.db` in the directory the app was started from. To keep using such an index, quit the app and move the file to `~/.local/share/filemanager/`.

## Usage

These steps are for the terminal app. In the web app, all actions are buttons: choose a source on the left, then use its tabs and the `⋯` menu.

1. Press `a` to add a source. Give it a name, choose the folder to index and whether to read text in its images (OCR).
2. Select the source in the table and press `i` to index it. The progress appears at the bottom of the screen.
3. Press `d` to open the duplicates of the selected source.
4. In the duplicates view, move to a file and press `x` (or `Del`) to delete it. Confirm with `y`. To delete several files at once, select them with `Space` first. If you select all copies in a group, you have to check a box in the dialog before you can confirm, because no copy would be left.
5. Press `c` to compare the selected source with another one. Both have to be indexed. Files that exist in both are listed with the name of their source and can be deleted the same way. To keep only the copies of one source, press `1` or `2` on a group, which selects the copies in the other source. Press `a` to do the same in all groups, change single groups if needed, and press `x` to delete the selected copies. In the web app, use the *Keep* buttons.
6. Press `s` to search the text of the files in the selected source. Press `Enter` on a result to show it in your file manager.
7. Press `t` to see how many files of each type the selected source has.
8. Press `f` to find the development folders in the selected source. All of them are selected at first; deselect the ones to keep, then press `x` to delete the rest.
9. Press `v` to find the DVDs in the selected source. Deselect the ones to keep as they are, then press `c` to convert the rest. The progress appears at the bottom of the main screen. Press `v` again to stop.

10. Press `b` to browse the files and folders in the selected source. Press `Enter` to open a folder and `Backspace` to go up. Press `x` to delete what is under the cursor, or select several with `Space` first.
11. Press `e` to find the empty folders in the selected source. All of them are selected at first; deselect the ones to keep, then press `x` to delete the rest.

### Remote drives

A source can also be a folder on another computer that is reachable over SSH, or in a Nextcloud. An SSH server needs SFTP and the `sha256sum` command.

For a Hetzner Storage Box:

1. Turn on *SSH Support* for it in the Hetzner Console, and *External Reachability* if you are not in Hetzner's network.
2. Put your public SSH key in `.ssh/authorized_keys` on the Storage Box, or use its password instead.
3. Add a source and choose the remote drive. The server is `u12345.your-storagebox.de`, the port `23` and the user name `u12345`. Leave the folder empty to use everything on it.
4. The first time, compare the fingerprint that is shown with the one that Hetzner gives for your Storage Box, and confirm it.

For a Hetzner Storage Share, or another Nextcloud:

1. In Nextcloud, open the security settings of your account and create an app password.
2. Add a source and choose Nextcloud. The server is `nx12345.your-storageshare.de`, the port `443`, and the user name is the one that you log in to Nextcloud with. Leave the folder empty to use all of your files.

The server needs a valid HTTPS certificate, and Nextcloud has to be at the top level of the address, not in a subfolder.

SSH keys are taken from the SSH agent, `~/.ssh` and `~/.ssh/config`. Keys with a passphrase have to be in the agent. Passwords are stored in the keyring of your system, never in the database.

Everything works like for local sources, including comparing a local source with a remote one, except for converting DVDs.

To see what the app does on the server, open the server console: press `F12` in the terminal app (or `l` on the main screen), or choose *Show server console* at the bottom left in the web app. It lists running and recent commands, SFTP and WebDAV requests with their duration and errors. It is hidden by default, only kept in memory, and never contains passwords.

### Phone notifications

1. Install the [ntfy app](https://ntfy.sh) on your phone and subscribe to a topic.
2. Press `,` in filemanager and enter the same topic. To use your own ntfy server instead of `https://ntfy.sh`, change the server URL too.

When indexing finishes, the notification tells you the source, how many files were indexed and their size, how long it took and how many duplicates the source has. If files were removed from the index because they no longer exist on disk or are in the trash, it mentions them too. Nothing is sent when indexing fails.

On public servers like `ntfy.sh`, anyone who knows the topic can read its notifications, including the names of your sources. Choose a topic that is hard to guess. Servers that require a login are not supported. Leave the topic empty to turn notifications off.

### Key bindings

These are for the terminal app.

**Sources (main screen)**

| Key | Action |
| --- | --- |
| `a` | Add a source |
| `i` | Index or re-index the selected source |
| `d` | Show duplicates in the selected source |
| `c` | Compare the selected source with another one |
| `b` | Browse and delete the files and folders in the selected source |
| `t` | Show the file types in the selected source |
| `s` / `/` | Search the text of the files in the selected source |
| `f` | Find and delete development folders in the selected source |
| `e` | Find and delete empty folders in the selected source |
| `v` | Convert the DVDs in the selected source, or stop converting |
| `o` | Turn OCR on or off for the selected source |
| `r` | Reset the index of the selected source |
| `x` / `Del` | Delete the selected source from the index |
| `,` | Settings |
| `l` / `F12` | Show or hide the server console. `F12` works on all screens |
| `q` | Quit |

**Duplicates**

| Key | Action |
| --- | --- |
| `Space` / `Enter` / click | Select or deselect the file |
| `1` / `2` | Only when comparing: keep the copies of the first or second source in this group, by selecting the others. Press again to undo |
| `a` | Only when comparing: keep the same source in all groups as in this one |
| `f` | Switch between duplicate files and identical folders |
| `h` | Only for folders: show or hide groups with development folders |
| `c` | Clear the selection |
| `x` / `Del` | Delete the selected files, or the file under the cursor if none are selected |
| `Esc` | Back to the sources |

**Statistics**

| Key | Action |
| --- | --- |
| `Esc` / `t` | Back to the sources |

**Files**

| Key | Action |
| --- | --- |
| `Enter` / click | Open the folder, or select or deselect the file |
| `Backspace` / `←` | Go up to the folder above |
| `Space` | Select or deselect the file or folder |
| `a` | Select or deselect everything in the folder |
| `v` | Show the file in the file manager of your system. Only for sources on this computer |
| `d` | Download the file to `~/Downloads`. Only for remote sources |
| `r` | Load the folder again |
| `x` / `Del` | Delete the selected files and folders, or the one under the cursor if none are selected |
| `Esc` | Back to the sources |

**Development folders**

| Key | Action |
| --- | --- |
| `Space` / `Enter` | Select or deselect the folder |
| `t` | Select or deselect all folders of the same type |
| `a` | Select or deselect all folders |
| `x` / `Del` | Delete the selected folders |
| `Esc` | Back to the sources |

**Empty folders**

| Key | Action |
| --- | --- |
| `Space` / `Enter` | Select or deselect the folder |
| `a` | Select or deselect all folders |
| `x` / `Del` | Delete the selected folders |
| `Esc` | Back to the sources |

**DVDs**

| Key | Action |
| --- | --- |
| `Space` / `Enter` | Select or deselect the DVD |
| `a` | Select or deselect all DVDs |
| `t` | Switch between converting only the main title and all titles of the DVD |
| `c` | Convert the selected DVDs |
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
- Images (BMP, JPEG, PNG, TIFF, WebP) are also searched for text, unless OCR is not installed or turned off for the source. Installing OCR or changing the setting only affects images indexed afterwards. To read the images that are already in the index, reset it and index the source again. The OCR models are downloaded the first time an image is indexed. Large photos can take many seconds each.
- Text is also extracted from PDFs, regardless of the OCR setting. Only on remote drives, one setting applies to both. Scanned PDFs without a text layer are stored without text.
- The search uses SQLite's [FTS5](https://www.sqlite.org/fts5.html). A file has to contain all searched words. Words also match longer words that start with them (`rech` finds `Rechnung`), but not ones that only contain them. Case and accents are ignored, and `"quoted phrases"` have to match exactly. The best 100 matches are shown.
- Files of any size are indexed. Text is only read from PDFs and images up to **100 MiB**.
- Files on SSH servers are listed with a single `ls` command, or over SFTP if the server does not support its options, and hashed by the server with `sha256sum`. Only names, sizes and hashes are transferred. If reading text is turned on for the source, which it is not by default, PDFs and images are downloaded one at a time to a temporary file, which is deleted right away. Symbolic links are left out.
- Files in a Nextcloud are listed over WebDAV with a single request, or with one for each folder if the server does not manage that, for example because it takes too long. Every file is hashed by the server with a request of its own. Nextcloud stores this hash as the checksum of the file, in place of the one it had. Files that the server cannot hash, because it takes too long or because they were shared with you without the permission to change them, are downloaded and hashed on this computer without being saved.
- If the connection to a server is lost while indexing, files that are done stay in the index. Files that the server cannot hash are reported at the end.
- The statistics tell file types apart by extension only. Unknown extensions and files without one are listed as *Other*.
- Trash folders of drives, like `.Trash-1000`, are left out when indexing and when searching for DVDs. Files from them that are already in the index are removed the next time the source is indexed.
- Re-indexing a source adds files whose path is not in the index yet and removes files that no longer exist on disk. Moved or renamed files are removed under their old path and added under the new one. Files whose content was changed outside the app are not noticed.
- If the source folder itself is missing, for example because a drive is not connected, indexing fails and the index is kept.
- The duplicates view (`d`) searches **within one source**, comparing (`c`) searches **across two sources**. Comparing lists only files that exist in both, with all of their copies. Sources whose folders overlap cannot be compared, because they share the same files on disk. After keeping one source in every group and deleting the rest, the two sources have no indexed content in common. Each can still have duplicates within itself, which the duplicates view shows. For the same reason, two remote sources on one server can only be compared if they use the same login, and a Storage Box cannot be compared with its sub-accounts.
- If you have also mounted a remote drive as a folder, a file in it could be the same one as on the remote source. Files on mounted network drives therefore do not count as copies of remote files when deleting.
- A Nextcloud can include other drives, like a Storage Box, and shares from other servers. Files in them do not count as copies of files outside of this Nextcloud when deleting, because they could be the same ones. The same applies to local files in a folder that the Nextcloud app synchronizes.
- Files that are deleted from a Nextcloud usually go to its trash bin, where they can be restored but still take up space.
- Two folders are identical if they have the same tree of folders and the same number of files, and the files in the same places have the same hashes. The names of files and folders do not matter, but groups in which they differ are marked, because the names in the deleted folder are lost. Only the topmost identical folders are listed. A folder in one of them is only listed too if it has more copies elsewhere.
- Identical folders are found with the index, which does not contain empty folders, for example. Before a folder is deleted, it is therefore read again completely, together with its copy. It is kept if they are not identical on disk, or if it contains symbolic links or anything that cannot be read. The last copy of a folder is always kept.
- Groups with development folders like `node_modules` are hidden at first, because deleting one copy can break the project it belongs to.
- Before a duplicate is deleted, it is compared with the other copies on disk. If one of them is on a remote drive, both are hashed again instead. If no identical copy is left, for example because the index is outdated, the file is kept. This also applies to bulk deletion, except for groups in which you selected all copies and agreed to delete them.
- Resetting a source removes all of its files from the index, but keeps the source and its settings. Indexing it again then picks up changed files and extracts all text from scratch.
- Deleting a source removes it and its files from the index only. The files on disk are kept.
- The file browser shows what is on disk right now, including hidden files and trash folders, so the source does not have to be indexed. Symbolic links are shown but not followed, and deleting one keeps what it points to. Folders are deleted with everything in them, and their files are removed from the index of all sources. It does not check whether deleted files have another copy.
- Files on remote sources can be downloaded from the file browser. The web app passes them on to your browser. The terminal app saves them in `~/Downloads`, continues in the background when you leave the file browser, and never overwrites existing files. Downloads that are not finished when it is quit are removed.
- The preview of the web app shows what the browser supports. TIFF and HEIC images and some videos only work in some browsers, and Office documents cannot be shown. Everything else is shown as text if it looks like one, up to the first 512 KiB. Web pages are shown as text too, so that no scripts in them are run.
- Previews of files on remote sources are passed on from the server without being saved. Symbolic links that lead out of the source are not opened.
- The file browser refuses to delete the index and the environment filemanager itself runs in. Nothing can be deleted while the folder is being indexed or its DVDs are being converted.
- Development folders are searched on disk, so the source does not have to be indexed. These are found:
  - by name: `.git`, `.venv`, `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`, `.next`, `.nuxt`, `.svelte-kit`, `.parcel-cache`, `.turbo`
  - only if they belong to a project: `venv` and `env` with a `pyvenv.cfg`, `target` next to a `Cargo.toml` or `pom.xml`, `.gradle` next to a Gradle build file, `packages` (Visual Studio / C#) if every folder in it is a NuGet package with its `.nupkg` file
- Other hidden folders are not searched for development folders, because installed programs like `~/.nvm` keep their own there. Symbolic links and the environment filemanager itself runs in are left out too.
- On SSH servers, development folders are deleted with `rm` on the server. Folders whose path has spaces or special characters are deleted file by file over SFTP, because restricted shells could misunderstand such a path.
- Deleting development folders removes them from disk **and** their files from the index of all sources. This cannot be undone. Most of them can be created again by their tools, but deleting `.git` loses the history of the repository, including commits that were never pushed.
- A folder is empty if there is nothing in it, or only folders that are empty themselves. Only the topmost empty folders are listed, and they are deleted with the empty folders in them. Every file counts as content, including hidden ones like `.DS_Store`, and so do symbolic links and folders that cannot be read. The source folder itself is never deleted.
- Empty folders are searched on disk, so the source does not have to be indexed. Hidden folders and development folders are only listed if they are empty as a whole. Empty folders inside of others, like `.git`, are left out, because programs can need them.
- Before an empty folder is deleted, it is checked again, and kept if there is anything in it by now.
- DVDs are converted one at a time with HandBrake, to H.264 video at quality 20. All audio tracks, subtitles and chapters are kept. AC3, AAC and MP3 audio is copied, other formats are converted to AAC. Not all players show the subtitles, since they are stored as pictures.
- Only the longest title of a DVD is converted, unless you switch it to all titles. The others, like extras, are lost when the folder is deleted. Titles shorter than 10 seconds are always ignored.
- `Film/VIDEO_TS` becomes `Film.mp4` next to the `Film` folder, which is deleted. If `Film` contains other files too, or is the source folder itself, it is kept with the mp4 inside, and only the DVD files are deleted. With several titles, the files are called `Film - Title 1.mp4` and so on. Existing files are never overwritten.
- A DVD is only deleted after its mp4 files were checked to have the full length and all audio tracks. If anything fails, or converting is stopped, the DVD is kept.
- Copy protected DVDs cannot be converted. DVDs with titles that cannot be read are not selected at first, because their film could be missing.
- A source cannot be indexed while its DVDs are being converted. The new mp4 files are added to the index the next time it is indexed.
- Deleting a file removes it from disk **and** from the index. This cannot be undone.

The database has four tables, plus the search index `files_fts`, which triggers keep in sync with `files`:

| Table | Columns |
| --- | --- |
| `sources` | `id`, `name`, `path`, `ocr_enabled`, and for remote drives `host`, `port`, `username`, `uses_password` |
| `files` | `id`, `source_id`, `path`, `size_bytes`, `hash`, `text_content` (optional) |
| `settings` | `key`, `value`, including a salted scrypt hash of the web app's password |
| `sessions` | `token_hash`, `expires`, the browsers that are logged in |

## Project structure

```
src/filemanager/
├── entities.py       # File and Source dataclasses
├── database.py       # SQLite schema and queries
├── crawler.py        # Walks a source, hashes its files and reads text from images and PDFs
├── remote.py         # Lists, hashes and deletes files on SSH servers
├── remotelog.py      # Remembers what was run on servers, for the SSH console
├── browser.py       # Lists and deletes the files and folders of a source
├── devfolders.py     # Finds and deletes development folders like node_modules
├── emptyfolders.py   # Finds and deletes empty folders
├── dvd.py            # Finds DVD folders and converts them to mp4 with HandBrake
├── ocr.py            # Reads text from images with PaddleOCR
├── pdf.py            # Extracts text from PDFs with pypdfium2
├── notifications.py  # Sends phone notifications with ntfy
├── filetypes.py      # Sorts files into types by extension
├── formatting.py     # Formats sizes, counts and durations
├── search.py         # Parses search input, builds text snippets
├── folders.py        # Finds identical folders and deletes the copies
├── tasks.py          # Finds duplicate groups within and across sources, deletes files
├── ui.py             # Textual app: screens, dialogs, widgets
├── web.py            # Server and API of the web app
├── login.py          # Password and sessions of the web app
├── jobs.py           # Background work of the web app
└── webui/            # The built pages, created from web/

web/src/
├── api.ts            # Calls the API, types of its answers
├── router.tsx        # Addresses of the pages
├── LoginGate.tsx     # Login page, shown until the user is logged in
├── App.tsx           # Navigation and frame around all pages
├── ActivityPanel.tsx # Progress and messages of background work
├── RemoteConsole.tsx # The commands that were run on servers
├── dialogs.tsx       # Adding a source, choosing a folder, settings
├── sourceActions.tsx # Indexing, OCR, resetting and deleting a source
├── components.tsx    # Small parts that several pages share
└── pages/            # One file for each page
```

## Development

Type checking uses pyright in strict mode:

```sh
uv run --extra ocr pyright
npm --prefix web run typecheck
```

To see changes to the web app right away, start `uv run filemanager --web --no-browser` and `npm --prefix web run dev` side by side, and open the address that the second one prints. The Python server has to be restarted after changes to it.

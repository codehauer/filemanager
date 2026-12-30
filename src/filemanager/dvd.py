from collections.abc import Callable, Iterator
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
from sqlite3 import Error as DatabaseError, connect
import subprocess
from threading import Event
from typing import Any

from filemanager.crawler import is_trash_folder, remove_missing_files
from filemanager.entities import Dvd, DvdTitle, Source

HANDBRAKE = "HandBrakeCLI"

VIDEO_FOLDER = "video_ts"
DVD_FOLDERS = {VIDEO_FOLDER, "audio_ts", "jacket_p"}
DVD_SUFFIXES = {".vob", ".ifo", ".bup", ".mp2"}
# Files that file managers create on their own. They are not worth keeping a folder for.
JUNK_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}

# Shorter titles are ignored, since they are usually logos or menu backgrounds.
MIN_TITLE_SECONDS = 10

SECTOR_SIZE = 2048
SAMPLED_SECTORS = 500

ENCODER_OPTIONS = [
    "--format", "av_mp4", "--markers",
    "--encoder", "x264", "--quality", "20", "--encoder-preset", "medium",
    # Only deinterlaces frames that are interlaced.
    "--comb-detect", "--decomb",
    # Keeps all languages. Formats that few players support in an mp4, like DTS, are converted without losing surround sound.
    "--all-audio", "--aencoder", "copy", "--audio-copy-mask", "aac,ac3,mp3", "--audio-fallback", "av_aac", "--mixdown", "5point1",
    "--all-subtitles", "--subtitle-default=none", "--subtitle-burned=none",
]

class ConversionError(Exception):
    """A DVD could not be converted. Its folder was kept."""

class ConversionStopped(Exception):
    pass

def is_handbrake_installed() -> bool:
    return shutil.which(HANDBRAKE) is not None

# Finding DVDs

def find_dvd_folders(source: Source) -> list[Path]:
    """Returns the folders of a source that contain a VIDEO_TS folder with videos. Symbolic links and the trash are left out."""
    if source.remote is not None:
        raise OSError("DVDs can only be converted if they are on this computer.")
    source_path = Path(source.path)
    if not source_path.is_dir():
        raise FileNotFoundError(f"The folder {source_path} does not exist or is not available.")

    found: list[Path] = []
    for folder, names, _ in os.walk(source_path):
        video_folder = find_video_folder(Path(folder))
        if video_folder is not None:
            found.append(Path(folder))
            names.remove(video_folder.name)
        names[:] = sorted(name for name in names if not is_trash_folder(name))
    return found

def find_video_folder(folder: Path) -> Path | None:
    try:
        for path in folder.iterdir():
            if path.name.casefold() == VIDEO_FOLDER and path.is_dir() and not path.is_symlink() and list_vobs(path):
                return path
    except OSError:
        pass  # Folders that cannot be read are skipped.
    return None

def list_vobs(video_folder: Path) -> list[Path]:
    return sorted(path for path in video_folder.iterdir() if path.suffix.casefold() == ".vob")

def list_dvd_files(folder: Path) -> tuple[list[Path], bool]:
    """Returns the files that belong to the DVD in a folder, and whether the folder contains anything else."""
    files: list[Path] = []
    has_others = False
    for path in folder.iterdir():
        if path.name.casefold() in DVD_FOLDERS and path.is_dir() and not path.is_symlink():
            for child in path.iterdir():
                is_dvd_file = child.suffix.casefold() in DVD_SUFFIXES or child.name.casefold() in JUNK_FILES
                if is_dvd_file and child.is_file():
                    files.append(child)
                else:
                    has_others = True
        elif path.name.casefold() in JUNK_FILES and path.is_file():
            files.append(path)
        else:
            has_others = True
    return files, has_others

# Reading DVDs

def read_dvd(folder: Path) -> Dvd:
    """Reads which titles a DVD has. If that is not possible, the returned DVD has no titles but an error."""
    dvd = Dvd(path=str(folder))
    try:
        dvd.size_bytes = sum(path.stat().st_size for path in list_dvd_files(folder)[0])
        video_folder = find_video_folder(folder)
        if video_folder is None:
            raise ConversionError("The VIDEO_TS folder is gone.")
        if is_encrypted(video_folder):
            raise ConversionError("copy protected, cannot be read")
        dvd.titles, dvd.unreadable_titles = scan_titles(video_folder)
        if not dvd.titles:
            raise ConversionError("no readable video, the files may be damaged or incomplete")
    except (OSError, ConversionError) as error:
        dvd.titles = []
        dvd.error = str(error)
    return dvd

def is_encrypted(video_folder: Path) -> bool:
    """
    Whether videos are still encrypted, which is the case if a DVD was copied file by file.

    HandBrake does not report this. It skips what it cannot read and still succeeds.
    """
    for path in list_vobs(video_folder):
        sector_count = path.stat().st_size // SECTOR_SIZE
        with open(path, "rb") as file:
            for number in range(0, sector_count, max(1, sector_count // SAMPLED_SECTORS)):
                file.seek(number * SECTOR_SIZE)
                sector = file.read(21)
                # Each sector holds one packet of video (0xE0), audio (0xC0 to 0xDF) or other audio and subtitles (0xBD).
                if len(sector) < 21 or sector[14:17] != b"\0\0\1" or not (sector[17] == 0xBD or 0xC0 <= sector[17] <= 0xEF):
                    continue
                if sector[20] & 0xC0 == 0x80 and sector[20] & 0x30:
                    return True
    return False

def scan_titles(path: Path, previews: int = 1) -> tuple[list[DvdTitle], int]:
    """Returns the titles of a DVD or video file, and how many more it should have that could not be read."""
    process = subprocess.run(
        [HANDBRAKE, "--input", str(path), "--title", "0", "--min-duration", str(MIN_TITLE_SECONDS), "--previews", f"{previews}:0", "--json"],
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
    )
    _, marker, output = process.stdout.partition("JSON Title Set:")
    if not marker:
        return [], 0
    try:
        data: dict[str, Any] = json.JSONDecoder().raw_decode(output.strip())[0]
        titles = [
            DvdTitle(
                number=title["Index"],
                # Durations are more precise in ticks, of which a second has 90,000.
                seconds=title["Duration"]["Ticks"] / 90000,
                audio_count=len(title["AudioList"]),
            )
            for title in data["TitleList"]
        ]
    except (ValueError, KeyError, TypeError) as error:
        raise ConversionError("The answer of HandBrake could not be read.") from error
    return titles, count_unreadable_titles(process.stderr, {title.number for title in titles})

def count_unreadable_titles(log: str, readable: set[int]) -> int:
    """HandBrake leaves out titles that it cannot read, which only shows in its log."""
    missing: set[int] = set()
    number: int | None = None
    for line in log.splitlines():
        if match := re.search(r"scan: scanning title (\d+)", line):
            number = int(match[1])
            missing.add(number)
        elif number is not None and "scan:" in line and ("too short" in line or "duplicate" in line):
            missing.discard(number)
    return len(missing - readable)

# Converting DVDs

class DvdConverter:
    """
    Converts DVDs to mp4 files one after the other and deletes the folder of each one that succeeded.

    run is meant for a background thread. The attributes can be read from other threads to show the progress.
    """

    def __init__(self, database_path: str, source: Source, dvds: list[Dvd]) -> None:
        self.source = source
        self.dvds = dvds
        self.current = 0
        """Index of the DVD that is being converted."""
        self.progress = 0.0
        """Share of the current DVD that is done, from 0 to 1."""
        self.eta_seconds: int | None = None
        """Time left for the current title."""
        self.converted: list[Dvd] = []
        self.new_bytes = 0
        """Size of all created files."""
        self.errors: list[str] = []
        self.is_done = False
        self._database_path = database_path
        self._stop = Event()
        self._process: subprocess.Popen[str] | None = None

    @property
    def was_stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        """Stops converting. The folder of the current DVD is kept and its unfinished mp4 file deleted."""
        self._stop.set()
        process = self._process
        if process is not None:
            process.terminate()

    def run(self) -> None:
        try:
            for self.current, dvd in enumerate(self.dvds):
                self.progress = 0.0
                self.eta_seconds = None
                try:
                    self._convert(dvd)
                except ConversionStopped:
                    return
                except (OSError, ConversionError, DatabaseError) as error:
                    self.errors.append(f"{Path(dvd.path).name}: {error}")
        finally:
            self.is_done = True

    def _convert(self, dvd: Dvd) -> None:
        folder = Path(dvd.path)
        video_folder = find_video_folder(folder)
        if video_folder is None:
            raise ConversionError("The VIDEO_TS folder is gone.")
        titles = dvd.chosen_titles
        total_seconds = sum(title.seconds for title in titles)

        # The file replaces the folder, unless the folder is still needed.
        is_source = folder.resolve() == Path(self.source.path).resolve()
        target = folder if is_source or list_dvd_files(folder)[1] else folder.parent

        partial_paths: list[Path] = []
        try:
            done_seconds = 0.0
            for title in titles:
                partial_path = target / f".{folder.name}.{title.number}.part.mp4"
                partial_paths.append(partial_path)

                def on_progress(share: float, start: float = done_seconds, seconds: float = title.seconds) -> None:
                    self.progress = (start + share * seconds) / total_seconds

                self._encode(video_folder, title, partial_path, on_progress)
                check_video(partial_path, title)
                done_seconds += title.seconds

            if self.was_stopped:
                raise ConversionStopped
            for title, partial_path in zip(titles, partial_paths):
                # The video has to be on the disk for sure before the original is deleted.
                with open(partial_path, "rb") as file:
                    os.fsync(file.fileno())
                name = folder.name if len(titles) == 1 else f"{folder.name} - Title {title.number}"
                self.new_bytes += partial_path.stat().st_size
                partial_path.rename(find_free_path(target, name))
        finally:
            for partial_path in partial_paths:
                partial_path.unlink(missing_ok=True)

        try:
            delete_dvd(folder, keep_folder=is_source)
        except OSError as error:
            raise ConversionError(f"Converted, but the folder could not be deleted completely: {error}") from error
        finally:
            with closing(connect(self._database_path)) as connection:
                remove_missing_files(connection, str(folder))
        self.converted.append(dvd)

    def _encode(self, video_folder: Path, title: DvdTitle, path: Path, on_progress: Callable[[float], None]) -> None:
        command = [HANDBRAKE, "--input", str(video_folder), "--title", str(title.number), "--output", str(path), "--json", *ENCODER_OPTIONS]
        with subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
        ) as process:
            self._process = process
            if self.was_stopped:
                process.terminate()  # stop was called before there was a process to stop.
            assert process.stdout is not None
            for name, value in read_progress(process.stdout):
                if name == "Progress":
                    on_progress(value)
                else:
                    self.eta_seconds = int(value) if value > 0 else None
        self._process = None
        if self.was_stopped:
            raise ConversionStopped
        if process.returncode != 0:
            raise ConversionError(
                f"HandBrake could not convert title {title.number} (error {process.returncode}). "
                "The DVD may be damaged, or the disk full or write-protected."
            )

def read_progress(lines: Iterator[str]) -> Iterator[tuple[str, float]]:
    """Yields the values of Progress and ETASeconds that HandBrake reports while encoding."""
    is_encoding = False
    for line in lines:
        if match := re.search(r'"State": "(\w+)"', line):
            is_encoding = match[1] == "WORKING"
        elif is_encoding and (match := re.search(r'"(Progress|ETASeconds)": (-?[\d.]+(?:e-?\d+)?)', line)):
            yield match[1], float(match[2])

def check_video(path: Path, title: DvdTitle) -> None:
    """
    Raises a ConversionError unless the file is as long as the title it was made from and has all of its audio tracks.

    HandBrake skips parts that it cannot read and can still report success.
    """
    videos, _ = scan_titles(path)
    if not videos:
        raise ConversionError(f"The video made from title {title.number} cannot be played.")
    video = videos[0]
    if video.seconds < title.seconds * 0.99 - 2:
        raise ConversionError(
            f"Only {video.seconds / 60:.1f} of {title.seconds / 60:.1f} minutes of title {title.number} could be read. The DVD may be damaged."
        )
    if video.audio_count < title.audio_count:
        raise ConversionError(f"Only {video.audio_count} of {title.audio_count} audio tracks of title {title.number} could be converted.")

def find_free_path(folder: Path, name: str) -> Path:
    path = folder / f"{name}.mp4"
    number = 2
    while path.exists() or path.is_symlink():
        path = folder / f"{name} ({number}).mp4"
        number += 1
    return path

def delete_dvd(folder: Path, keep_folder: bool) -> None:
    """Deletes the files of a DVD, and the folders that are empty afterwards. Anything else in the folder is kept."""
    files, has_others = list_dvd_files(folder)
    for path in files:
        path.unlink()
    for path in list(folder.iterdir()):
        if path.name.casefold() in DVD_FOLDERS and path.is_dir() and not path.is_symlink() and not any(path.iterdir()):
            path.rmdir()
    if not has_others and not keep_folder and not any(folder.iterdir()):
        folder.rmdir()

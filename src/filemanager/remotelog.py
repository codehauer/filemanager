"""Remembers what the app does on servers, so that it can be shown in a console for finding problems."""

from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import count
from threading import Lock
import time
from typing import Literal

from filemanager.entities import StoppedError

MAX_FINISHED_ENTRIES = 200

# Commands for hashing contain up to 50 paths.
MAX_TEXT_LENGTH = 1000

@dataclass
class RemoteLogEntry:
    """One command, or one SFTP or WebDAV request. Passwords are never part of it."""
    id: int
    started: float
    """Seconds since 1970."""
    server: str
    command: str
    status: Literal["running", "done", "failed", "stopped"] = "running"
    seconds: float = 0
    """How long it took, or how long it has been running."""
    detail: str = ""
    """What came out of it, like an error message."""

def _clean(text: str) -> str:
    """Shortens a text and escapes line breaks and control characters, which file names can contain."""
    left_out = len(text) - MAX_TEXT_LENGTH
    if left_out > 0:
        text = f"{text[:MAX_TEXT_LENGTH]}… ({left_out:,} more characters)"
    return "".join(char if char.isprintable() else char.encode("unicode_escape").decode() for char in text)

class RemoteLog:
    """Keeps everything that is running, and the last things that are finished. Can be used by several threads."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._ids = count(1)
        self._running: dict[int, RemoteLogEntry] = {}
        self._finished: deque[RemoteLogEntry] = deque(maxlen=MAX_FINISHED_ENTRIES)

    @contextmanager
    def record(self, server: str, command: str) -> Generator[RemoteLogEntry]:
        """Adds an entry that is running until the block ends. The block can set its status and detail."""
        entry = RemoteLogEntry(next(self._ids), time.time(), server, _clean(command))
        started = time.monotonic()
        with self._lock:
            self._running[entry.id] = entry
        try:
            yield entry
        except (GeneratorExit, StoppedError):
            entry.status = "stopped"
            raise
        except BaseException as error:
            entry.status = "failed"
            entry.detail = (error.strerror if isinstance(error, OSError) else None) or str(error) or type(error).__name__
            raise
        finally:
            with self._lock:
                entry.seconds = time.monotonic() - started
                entry.detail = _clean(entry.detail)
                if entry.status == "running":
                    entry.status = "done"
                del self._running[entry.id]
                self._finished.append(entry)

    def get_entries(self) -> list[RemoteLogEntry]:
        """Returns copies of the entries in the order in which they were started."""
        now = time.time()
        with self._lock:
            running = [replace(entry, seconds=max(0, now - entry.started)) for entry in self._running.values()]
            entries = [*map(replace, self._finished), *running]
        return sorted(entries, key=lambda entry: entry.id)

remote_log = RemoteLog()
"""The log of this process. It is only kept in memory."""

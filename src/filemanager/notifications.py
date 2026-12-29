"""Sends push notifications to phones and other devices with ntfy (https://ntfy.sh)."""

from http.client import HTTPException
import json
import re
from typing import cast
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from filemanager.entities import IndexSummary, NtfySettings, Source
from filemanager.formatting import format_duration, format_size, plural

TIMEOUT_SECONDS = 10

def is_valid_topic(topic: str) -> bool:
    """Whether ntfy accepts a topic with this name."""
    return re.fullmatch(r"[-_A-Za-z0-9]{1,64}", topic) is not None

def is_valid_server_url(url: str) -> bool:
    """Whether this is the address of a server, without a topic or anything else behind it."""
    try:
        parts = urlsplit(url)
        parts.port  # Raises if the port is not a number.
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and not re.search(r"\s", url)
        and "@" not in parts.netloc
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    )

def index_message(summary: IndexSummary) -> str:
    """The text of the notification about a finished indexing run."""
    lines = [
        f"Indexed: {plural(summary.added_files, 'new file')} ({format_size(summary.added_bytes)})",
        f"Total in source: {plural(summary.total_files, 'file')} ({format_size(summary.total_bytes)})",
        f"Time: {format_duration(summary.seconds)}",
    ]
    if summary.duplicate_files:
        lines.append(f"Duplicates: {plural(summary.duplicate_files, 'file')} in {plural(summary.duplicate_groups, 'group')}")
    else:
        lines.append("Duplicates: none")
    if summary.removed_files:
        lines.append(f"Removed: {plural(summary.removed_files, 'file')} deleted or in the trash")
    return "\n".join(lines)

def send_index_notification(settings: NtfySettings, source: Source, summary: IndexSummary) -> None:
    """Sends the notification about a finished indexing run. Raises an OSError if that fails."""
    publish(settings, f"Indexed {source.name}", index_message(summary))

def publish(settings: NtfySettings, title: str, message: str) -> None:
    """Sends a notification to the topic in the settings and waits for the server. Raises an OSError if that fails."""
    # Sent as JSON instead of with headers, because headers cannot hold every character a title can have.
    request = Request(
        settings.server_url.rstrip("/") + "/",
        data=json.dumps({"topic": settings.topic, "title": title, "message": message}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            answer: object = json.loads(response.read())
    except HTTPError as error:
        raise OSError(f"{settings.server_url} refused the notification: {error.code} {error.reason}") from error
    except URLError as error:
        raise OSError(f"Could not reach {settings.server_url}: {error.reason}") from error
    except (HTTPException, ValueError) as error:
        raise OSError(f"{settings.server_url} did not answer like an ntfy server.") from error

    # urllib turns a redirected POST into a GET, which succeeds without publishing anything.
    if not isinstance(answer, dict) or cast(dict[str, object], answer).get("event") != "message":
        raise OSError(f"{settings.server_url} did not confirm the notification. Check the server URL.")

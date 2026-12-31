"""The login of the web app: one password for the whole app, and sessions for the browsers that know it."""

from base64 import b64decode, b64encode
from getpass import getpass
from hashlib import scrypt, sha256
from hmac import compare_digest
from ipaddress import IPv6Address, ip_address, ip_network
import secrets
from sqlite3 import Connection
import sys
from threading import Lock
import time

from filemanager.database import add_session, delete_session, get_password_hash, has_session

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
SESSION_SECONDS = 7 * 24 * 60 * 60

MAX_FAILURES = 10
FAILURE_SECONDS = 15 * 60

# What OWASP recommends if 128 MiB of memory for each login is too much. This needs 32 MiB.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 3

class TooManyFailuresError(Exception):
    pass

# Passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _run_scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    # With the parameters, so that changing them later does not make existing passwords invalid.
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b64encode(salt).decode()}${b64encode(digest).decode()}"

def is_password_correct(password: str, password_hash: str) -> bool:
    _, n, r, p, salt, digest = password_hash.split("$")
    return compare_digest(_run_scrypt(password, b64decode(salt), int(n), int(r), int(p)), b64decode(digest))

def _run_scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)

def ask_for_password() -> str:
    """Asks for a new password in the terminal, or reads it from the first line of the input if that is not a terminal."""
    if sys.stdin.isatty():
        password = getpass(f"New password for the web app (at least {MIN_PASSWORD_LENGTH} characters): ")
        if getpass("Repeat it: ") != password:
            raise ValueError("The passwords are not the same.")
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValueError(f"The password needs {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters.")
    return password

# Sessions

def _hash_token(token: str) -> str:
    # Tokens are long and random, so unlike passwords they do not need a slow hash.
    return sha256(token.encode()).hexdigest()

def is_logged_in(connection: Connection, token: str | None) -> bool:
    return token is not None and has_session(connection, _hash_token(token), time.time())

def log_out(connection: Connection, token: str) -> None:
    delete_session(connection, _hash_token(token))

class LoginGuard:
    """Checks passwords, and slows down guessing them."""

    def __init__(self) -> None:
        # Only one password is checked at a time. Otherwise, many logins at once could use up the memory, and get more
        # attempts than allowed.
        self._lock = Lock()
        self._failures: dict[str, list[float]] = {}

    def log_in(self, connection: Connection, password: str, client: str) -> str | None:
        """Returns the token of a new session, or None if the password is wrong."""
        client = _get_client_key(client)
        with self._lock:
            self._forget_old_failures()
            if len(self._failures.get(client, [])) >= MAX_FAILURES:
                raise TooManyFailuresError("Too many wrong passwords. Try again in a few minutes.")
            password_hash = get_password_hash(connection)
            if password_hash is None or not is_password_correct(password, password_hash):
                self._failures.setdefault(client, []).append(time.monotonic())
                return None
            self._failures.pop(client, None)
            token = secrets.token_urlsafe(32)
            now = time.time()
            add_session(connection, _hash_token(token), now + SESSION_SECONDS, now)
            return token

    def _forget_old_failures(self) -> None:
        oldest = time.monotonic() - FAILURE_SECONDS
        for client, times in list(self._failures.items()):
            if times[-1] < oldest:
                del self._failures[client]

def _get_client_key(client: str) -> str:
    """Somebody with IPv6 usually has a whole /64 network of addresses, so all of them count as one."""
    try:
        address = ip_address(client)
    except ValueError:
        return client
    if isinstance(address, IPv6Address) and address.ipv4_mapped is None:
        return str(ip_network((int(address), 64), strict=False))
    return client

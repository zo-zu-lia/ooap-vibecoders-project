"""Read the signature date actually loaded by clamd, in the container's UTC zone."""
import os
import socket
import time
from datetime import datetime, timezone

MAX_AGE = 48 * 3600


class ScannerUnavailable(RuntimeError):
    pass


def connect(timeout):
    return socket.create_connection(
        (os.getenv("CLAMAV_HOST", "antivirus"), int(os.getenv("CLAMAV_PORT", "3310"))),
        timeout=timeout,
    )


def database_timestamp():
    try:
        with connect(2) as scanner:
            scanner.sendall(b"zVERSION\0")
            with scanner.makefile("rb") as stream:
                # clamd terminates z-commands with NUL then closes the connection.
                reply = stream.read(256)
        if not reply.startswith(b"ClamAV ") or not reply.endswith(b"\0"):
            raise ValueError
        _, version, date = reply[:-1].decode("ascii").split("/")
        stamp = datetime.strptime(date, "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc).timestamp()
        if not version.isdigit() or stamp > time.time():
            raise ValueError
        return int(stamp)
    except (OSError, ValueError, OverflowError) as exc:
        raise ScannerUnavailable("Cannot verify the active ClamAV signature date") from exc


def require_fresh_database():
    stamp = database_timestamp()
    if time.time() - stamp >= MAX_AGE:
        raise ScannerUnavailable("ClamAV signatures require an update")

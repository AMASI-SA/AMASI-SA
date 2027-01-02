"""Private local refusal state, shared by the two worker roles, never app data."""
from contextlib import closing
import math
import os
from pathlib import Path
import sqlite3
import stat
import time


class ProviderCooldownError(ValueError):
    code = "worker_provider_cooldown_invalid"

    def __init__(self):
        super().__init__(self.code)


class ProviderCooldown:
    """Do not claim another task before an announced wait has elapsed.

    A supplied path is durable and serializes both containers with SQLite.
    Without a path, single-shot diagnostics use process-local state only.
    No identity, merchant address, response text or credentials are stored.
    """

    def __init__(self, path=None, *, clock=None):
        self.path = Path(path) if path else None
        self.clock = clock or time.time
        self._until = 0

    def _now(self):
        value = self.clock()
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
            raise ProviderCooldownError()
        return value

    def _connect(self):
        try:
            path = self.path
            checkout = Path(__file__).resolve().parents[2]
            if (not path.is_absolute() or path.name != "provider-cooldown.sqlite3"
                    or path.absolute() != path.resolve() or path.resolve().is_relative_to(checkout)):
                raise ProviderCooldownError()
            parent = path.parent.lstat()
            if not stat.S_ISDIR(parent.st_mode) or (os.name != "nt" and
                    (parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) & 0o077)):
                raise ProviderCooldownError()
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                os.close(descriptor)
            except FileExistsError:
                pass
            state = path.lstat()
            if (not stat.S_ISREG(state.st_mode) or state.st_nlink != 1 or state.st_size > 65536
                    or os.name != "nt" and (state.st_uid != os.geteuid() or stat.S_IMODE(state.st_mode) & 0o077)):
                raise ProviderCooldownError()
            connection = sqlite3.connect(str(path), timeout=5)
            try:
                connection.execute("PRAGMA trusted_schema=OFF")
                connection.execute("CREATE TABLE IF NOT EXISTS provider_cooldown (slot TEXT PRIMARY KEY, until_epoch TEXT NOT NULL)")
                return connection
            except BaseException:
                connection.close()
                raise
        except (OSError, ValueError, sqlite3.Error):
            raise ProviderCooldownError() from None

    @staticmethod
    def _read(connection):
        row = connection.execute("SELECT until_epoch FROM provider_cooldown WHERE slot='provider'").fetchone()
        if row is None:
            return 0
        value = row[0]
        if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 130:
            raise ProviderCooldownError()
        return int(value)

    def remaining(self):
        if self.path is not None:
            try:
                with closing(self._connect()) as connection:
                    self._until = max(self._until, self._read(connection))
            except sqlite3.Error:
                raise ProviderCooldownError() from None
        return max(0, self._until - math.floor(self._now()))

    def defer(self, seconds=None):
        if seconds is not None and (type(seconds) is not int or not 0 <= seconds < 10 ** 128):
            raise ProviderCooldownError()
        # An absent directive means one conservative hour. A valid directive
        # can lengthen this wait without any ten-second or interval cap.
        until = math.ceil(self._now()) + max(60, 3600 if seconds is None else seconds)
        if self.path is not None:
            try:
                with closing(self._connect()) as connection:
                    with connection:
                        connection.execute("BEGIN IMMEDIATE")
                        until = max(until, self._read(connection), self._until)
                        connection.execute("INSERT INTO provider_cooldown(slot,until_epoch) VALUES('provider',?) "
                            "ON CONFLICT(slot) DO UPDATE SET until_epoch=excluded.until_epoch", (str(until),))
            except sqlite3.Error:
                raise ProviderCooldownError() from None
        self._until = max(self._until, until)

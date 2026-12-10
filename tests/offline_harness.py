"""Offline integration harness: run the whole path with the network switched off.

The suite is offline by convention: mock model clients, scripted runners, no
API keys. This module turns that convention into a check. It replaces the
socket entry points with functions that record the attempt and raise, so a test
that drives a real Service or a real Pipeline fails loudly if anything
underneath opens a network connection.

Nothing in production code imports this module; it is test-only.
"""
import socket


class NetworkBlocked(RuntimeError):
    """Raised when code under the harness tries to open a network connection."""


class Offline:
    """Context manager that makes every network entry point raise and be recorded.

    with Offline() as net:
        run_something()
    assert net.attempts == []
    """

    _ENTRY_POINTS = ("connect", "connect_ex", "create_connection", "getaddrinfo", "gethostbyname")

    def __init__(self):
        self.attempts = []
        self._saved = {}

    def _blocked(self, name):
        def blocked(*args, **kwargs):
            self.attempts.append((name, str(args[1] if len(args) > 1 else (args[0] if args else ""))))
            raise NetworkBlocked("network access attempted: %s%s" % (name, args))
        return blocked

    def __enter__(self):
        if self._saved:
            raise RuntimeError("Offline harness is not re-entrant")
        try:
            for name in self._ENTRY_POINTS:
                target = socket if name in ("create_connection", "getaddrinfo", "gethostbyname") else socket.socket
                original = getattr(target, name)
                setattr(target, name, self._blocked(name))
                # Recorded only after the replacement took: an entry that refused the
                # patch was never modified, so it must not be restored later.
                self._saved[name] = (target, original)
        except BaseException:
            # A patch that fails part-way must not leave the socket module with some
            # entry points blocked and no way to lift them: put back everything that
            # was already replaced, then let the original error through unchanged.
            self._restore()
            raise
        return self

    def _restore(self):
        saved, self._saved = self._saved, {}
        for name, (target, original) in saved.items():
            try:
                setattr(target, name, original)
            except BaseException:
                # One entry that refuses to be put back must not keep the others
                # blocked; every remaining entry is still restored.
                continue

    def __exit__(self, *exc):
        self._restore()
        return False

    def __bool__(self):
        return True

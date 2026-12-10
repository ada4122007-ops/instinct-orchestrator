"""Offline integration harness: run the whole path with the network switched off.

The suite is offline by convention: mock model clients, scripted runners, no
API keys. This module turns that convention into a check. It replaces the
socket entry points listed in ``Offline.ENTRY_POINTS`` with functions that
record the attempt and raise, so a test that drives a real Service or a real
Pipeline fails loudly if anything underneath opens a network connection.

What is intercepted, exactly:

    socket.socket.connect        socket.socket.connect_ex
    socket.create_connection     socket.getaddrinfo
    socket.gethostbyname

Those are the doors a client library reaches for: an HTTP client resolves the
host through ``getaddrinfo`` and connects through ``connect``/``connect_ex``.
What is *not* intercepted, and is out of scope on purpose: a socket created and
connected before the block is entered, the datagram and raw paths
(``sendto``/``sendmsg``), ``create_server``/``bind`` (listening, not
connecting), and any code that keeps its own reference to one of the functions
above from before the block. A test that wants those covered has to block them
itself; the harness makes no claim about them.

Nothing in production code imports this module; it is test-only.
"""
import socket


class NetworkBlocked(RuntimeError):
    """Raised when code under the harness tries to open a network connection."""


class NetworkNotRestored(RuntimeError):
    """Raised when the harness cannot put a patched entry point back."""


class Offline:
    """Context manager that blocks the socket entry points in ENTRY_POINTS.

    with Offline() as net:
        run_something()
    assert net.attempts == []

    Entering is atomic: a patch that fails part-way is rolled back and the
    original error is re-raised. Leaving restores every entry it patched; an
    entry that cannot be put back stays recorded in ``_saved`` so it can be
    retried, and the failure is raised as ``NetworkNotRestored`` instead of
    being swallowed.
    """

    ENTRY_POINTS = ("connect", "connect_ex", "create_connection", "getaddrinfo", "gethostbyname")

    def __init__(self):
        self.attempts = []
        self._saved = {}
        # (name, error) for every entry a restore could not put back. Kept on the
        # instance so a restore failure is never lost when another exception is
        # already on its way out.
        self.restore_failures = []

    def _blocked(self, name):
        def blocked(*args, **kwargs):
            self.attempts.append((name, str(args[1] if len(args) > 1 else (args[0] if args else ""))))
            raise NetworkBlocked("network access attempted: %s%s" % (name, args))
        return blocked

    def __enter__(self):
        if self._saved:
            raise RuntimeError("Offline harness is not re-entrant")
        try:
            for name in self.ENTRY_POINTS:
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
            # If the rollback itself fails, the original error is still the one that
            # comes out; the unrestored entries stay recorded for a retry.
            try:
                self._restore()
            except NetworkNotRestored:
                # Recorded in self.restore_failures; the install error is still the
                # one that comes out, unchanged.
                pass
            raise
        return self

    def _restore(self):
        """Put every patched entry point back.

        Each entry is attempted even if an earlier one fails. An entry that could
        not be restored stays in ``_saved`` so a later call can retry it, and the
        failures are raised together: a blocked socket must never be left behind
        silently.
        """
        saved, self._saved = self._saved, {}
        failures = {}
        for name, (target, original) in saved.items():
            try:
                setattr(target, name, original)
            except BaseException as e:
                self._saved[name] = (target, original)
                self.restore_failures.append((name, e))
                failures[name] = e
        if failures:
            raise NetworkNotRestored(
                "could not restore %s: %s" % (", ".join(sorted(failures)),
                                              "; ".join(str(e) for e in failures.values())))

    def __exit__(self, *exc):
        try:
            self._restore()
        except NetworkNotRestored:
            if exc[1] is None:
                raise
            # A failing test is already on its way out: the restore failure stays
            # recorded in self.restore_failures instead of replacing it.
        return False

    def __bool__(self):
        return True

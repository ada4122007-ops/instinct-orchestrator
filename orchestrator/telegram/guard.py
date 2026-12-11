"""One bot token, one poller.

Telegram's ``getUpdates`` is a queue with one reader: two processes polling the same
token take updates from each other, and whichever commits the offset first makes the
other lose messages. That failure is silent - both bots look alive, one of them just
never answers - so it is refused at startup instead of diagnosed later.

Three checks, none of which ever prints the token:

1. **A reserved source.** The config names environment variables and files that other
   processes are known to use (the group bridge's token, for instance). If the room's
   token equals one of them, the front refuses to start.
2. **A host lock.** A lock file named by the token's fingerprint, holding the pid of the
   process that took it. A second front on the same host sees a live pid and refuses.
   A lock left by a dead process is taken over, so a kill does not need a manual clean-up.
3. **A fingerprint in the state file.** The state records which token it belongs to, so a
   front started with a different token cannot silently inherit another room's offset.

What it cannot see: a process on another machine, or a bridge that keeps the token in
memory only. The room's own bot is the answer to that, and the config says so.
"""
import errno
import hashlib
import os


class TokenConflict(Exception):
    """The token is already in use, or the state belongs to another token."""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def fingerprint(token):
    """A stable, non-reversible name for a token. Safe to log and to put in a file name."""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()[:16]


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# Fingerprints this process holds. The lock file covers another process; this covers a
# second front built inside the same one (a test, or a restart that never released).
_HELD = set()


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


class TokenGuard(object):
    def __init__(self, token, *, reserved_env=(), reserved_files=(), lock_dir=None,
                 environ=None, pid=None, alive=None):
        if not token:
            raise TokenConflict("no token to guard")
        self._token = str(token)
        self.fingerprint = fingerprint(self._token)
        self.reserved_env = [str(x) for x in (reserved_env or []) if x]
        self.reserved_files = [str(x) for x in (reserved_files or []) if x]
        self.environ = os.environ if environ is None else environ
        self.lock_dir = lock_dir
        self.pid = os.getpid() if pid is None else int(pid)
        self._alive = _pid_alive if alive is None else alive
        self._locked = False

    # -- the checks ------------------------------------------------------
    def conflicts(self):
        """Every reason the token may not be used here, as plain strings."""
        out = []
        for name in self.reserved_env:
            value = (self.environ.get(name) or "").strip()
            if value and value == self._token:
                out.append("the room token is the same value as $%s, which another "
                           "process is configured to poll with" % name)
        for path in self.reserved_files:
            value = _read(path)
            if value and value == self._token:
                out.append("the room token is the same value as the token in %s" % path)
        holder = self._lock_holder()
        if holder is not None:
            out.append("another front on this host is already polling this token "
                       "(pid %d, lock %s)" % (holder, self._lock_path()))
        return out

    def check(self):
        """Raise TokenConflict with every reason, or return None."""
        reasons = self.conflicts()
        if reasons:
            raise TokenConflict("; ".join(reasons), detail=self.fingerprint)
        return None

    def check_state(self, state_fingerprint):
        """Refuse a state file that belongs to a different token."""
        if not state_fingerprint:
            return None
        if state_fingerprint != self.fingerprint:
            raise TokenConflict(
                "the state file belongs to a different bot token (%s, this token is %s); "
                "point state_file at a new file or reuse the right token"
                % (state_fingerprint, self.fingerprint), detail=self.fingerprint)
        return None

    # -- the lock --------------------------------------------------------
    def _lock_path(self):
        return os.path.join(self.lock_dir, "orchestrator-telegram-%s.lock" % self.fingerprint)

    def _lock_holder(self):
        if (self.pid, self.fingerprint) in _HELD:
            return self.pid
        if not self.lock_dir:
            return None
        raw = _read(self._lock_path())
        if raw is None:
            return None
        try:
            pid = int(raw.split()[0])
        except (ValueError, IndexError):
            return None
        if pid == self.pid:
            return None
        return pid if self._alive(pid) else None

    def acquire(self):
        """Take the lock, or raise. A lock left by a dead pid is taken over."""
        if (self.pid, self.fingerprint) in _HELD:
            raise TokenConflict("this process already polls this token",
                                detail=self.fingerprint)
        if not self.lock_dir:
            _HELD.add((self.pid, self.fingerprint))
            self._locked = True
            return self.fingerprint
        os.makedirs(self.lock_dir, exist_ok=True)
        path = self._lock_path()
        for _ in range(2):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except OSError as e:
                if e.errno != errno.EEXIST:
                    raise
                holder = self._lock_holder()
                if holder is not None:
                    raise TokenConflict(
                        "another front on this host is already polling this token "
                        "(pid %d)" % holder, detail=self.fingerprint)
                # a stale lock: its process is gone, so it is ours to take
                try:
                    os.unlink(path)
                except OSError:
                    pass
                continue
            try:
                os.write(fd, ("%d %s\n" % (self.pid, self.fingerprint)).encode())
            finally:
                os.close(fd)
            _HELD.add((self.pid, self.fingerprint))
            self._locked = True
            return self.fingerprint
        raise TokenConflict("could not take the token lock %s" % path, detail=self.fingerprint)

    def release(self):
        _HELD.discard((self.pid, self.fingerprint))
        if not self._locked or not self.lock_dir:
            return False
        path = self._lock_path()
        raw = _read(path)
        if raw is not None:
            try:
                holder = int(raw.split()[0])
            except (ValueError, IndexError):
                holder = None
            if holder == self.pid:
                try:
                    os.unlink(path)
                except OSError:
                    return False
        self._locked = False
        return True

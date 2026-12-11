"""Who is in the room, what each one is for, and which capability runs it.

The roster is data, not code: ``agents/team.json`` names the leader and the
specialist agents, the handles people type after ``@``, the queue capability
each agent's work needs, and the soul file that carries its standing
instructions. Adding an agent is a roster edit plus a worker that serves its
capability - no change to the front.

Nothing here guesses. An agent whose capability has no worker in the service is
still listed (so the room can be inspected) but is marked unavailable, and the
front says so instead of queueing work nobody will ever run.
"""
import json
import os
import re

HANDLE_OK = re.compile(r"^[a-z0-9_]{2,32}$")


class RosterError(ValueError):
    pass


class Agent(object):
    __slots__ = ("handle", "name", "description", "requires", "soul", "enabled",
                 "aliases", "is_leader", "max_attempts", "timeout", "served")

    def __init__(self, handle, name, description="", requires=("llm",), soul=None,
                 enabled=True, aliases=(), is_leader=False, max_attempts=None,
                 timeout=None, served=True):
        self.handle = handle
        self.name = name
        self.description = description
        self.requires = list(requires)
        self.soul = soul
        self.enabled = bool(enabled)
        self.aliases = list(aliases)
        self.is_leader = bool(is_leader)
        self.max_attempts = max_attempts
        self.timeout = timeout
        # False means: the agent is in the roster, but no worker serves its
        # capability yet. The front says so plainly instead of queueing work
        # nobody will ever run.
        self.served = bool(served)

    @property
    def mention(self):
        return "@" + self.handle

    def soul_text(self, base_dir=None):
        """The standing instructions, read from disk at use time.

        A missing soul file is not an error: the agent then runs on its roster
        description alone, which is honest but thin, so the front reports it.
        """
        if not self.soul:
            return ""
        path = self.soul
        if not os.path.isabs(path) and base_dir:
            path = os.path.join(base_dir, path)
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def __repr__(self):
        return "<Agent %s requires=%s>" % (self.handle, self.requires)


class Roster(object):
    def __init__(self, agents, leader_handle="leader", source=None):
        self.agents = {}
        self._by_alias = {}
        self.source = source
        if not agents:
            raise RosterError("the roster is empty")
        for agent in agents:
            if not HANDLE_OK.match(agent.handle):
                raise RosterError("bad handle %r: 2-32 characters, a-z 0-9 _" % (agent.handle,))
            if agent.handle in self.agents:
                raise RosterError("duplicate handle %r" % (agent.handle,))
            if not agent.name:
                raise RosterError("agent %r needs a name" % (agent.handle,))
            if not agent.requires:
                raise RosterError("agent %r needs at least one capability" % (agent.handle,))
            self.agents[agent.handle] = agent
        if leader_handle not in self.agents:
            raise RosterError("leader %r is not in the roster" % (leader_handle,))
        self.leader_handle = leader_handle
        for agent in self.agents.values():
            for alias in [agent.handle] + list(agent.aliases) + [agent.name]:
                key = str(alias).strip().lower().lstrip("@")
                if not key:
                    continue
                other = self._by_alias.get(key)
                if other is not None and other != agent.handle:
                    raise RosterError("alias %r is claimed by both %r and %r"
                                      % (key, other, agent.handle))
                self._by_alias[key] = agent.handle

    # -- lookups ---------------------------------------------------------
    @property
    def leader(self):
        return self.agents[self.leader_handle]

    def get(self, handle):
        return self.agents.get((handle or "").lower().lstrip("@"))

    def resolve(self, token):
        """A typed token -> a roster handle, or None. Never a guess at a near miss."""
        return self._by_alias.get(str(token or "").strip().lower().lstrip("@"))

    def handles(self):
        return tuple(self.agents)

    def enabled_agents(self):
        return [a for a in self.agents.values() if a.enabled]

    def describe(self):
        lines = []
        for agent in self.agents.values():
            if not agent.enabled:
                flag = "  (مش متوصل)"
            elif not agent.served:
                # In the roster, but nothing serves its capability: say that here
                # too, so /agents never reads as if the agent were working.
                flag = "  (مش متوصل - مفيش worker للقدرة %s)" % ", ".join(agent.requires)
            else:
                flag = ""
            lines.append("%s %s - %s%s" % (agent.mention, agent.name,
                                           agent.description or "no description", flag))
        return "\n".join(lines)


def _capabilities(value, where):
    if isinstance(value, str):
        raise RosterError("%s: capabilities must be a list, not a string" % where)
    if not isinstance(value, list) or not value:
        raise RosterError("%s: capabilities must be a non-empty list" % where)
    out = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise RosterError("%s: every capability must be a non-empty string" % where)
        out.append(item.strip())
    return out


def load(path, base_dir=None):
    """Read the roster from JSON.

    ``base_dir`` resolves relative soul paths and is the directory the file
    lives in by default, so a roster copied with its souls keeps working.
    """
    path = os.path.abspath(path)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except OSError as e:
        raise RosterError("cannot read roster %s: %s" % (path, e))
    except ValueError as e:
        raise RosterError("roster %s is not JSON: %s" % (path, e))
    if not isinstance(doc, dict):
        raise RosterError("roster must be a JSON object")
    base = os.path.abspath(base_dir or os.path.dirname(path))
    leader_doc = doc.get("leader")
    if not isinstance(leader_doc, dict):
        raise RosterError("roster needs a 'leader' object")
    agents = []
    raw_agents = doc.get("agents")
    if not isinstance(raw_agents, list):
        raise RosterError("roster needs an 'agents' list")
    for i, item in enumerate([leader_doc] + raw_agents):
        where = "leader" if i == 0 else "agents[%d]" % (i - 1)
        if not isinstance(item, dict):
            raise RosterError("%s must be an object" % where)
        handle = str(item.get("handle") or "").strip().lower()
        requires = _capabilities(["llm"] if item.get("requires") is None
                                 else item.get("requires"), where)
        attempts = item.get("max_attempts")
        if attempts is not None and (isinstance(attempts, bool) or not isinstance(attempts, int)
                                     or attempts < 1):
            raise RosterError("%s.max_attempts must be an integer >= 1" % where)
        timeout = item.get("timeout")
        if timeout is not None and (isinstance(timeout, bool)
                                    or not isinstance(timeout, (int, float)) or timeout <= 0):
            raise RosterError("%s.timeout must be a number > 0" % where)
        aliases = item.get("aliases") or []
        if not isinstance(aliases, list):
            raise RosterError("%s.aliases must be a list" % where)
        agents.append(Agent(
            handle=handle,
            name=str(item.get("name") or handle),
            description=str(item.get("description") or ""),
            requires=requires,
            soul=item.get("soul"),
            enabled=bool(item.get("enabled", True)),
            aliases=aliases,
            is_leader=(i == 0),
            max_attempts=attempts,
            timeout=float(timeout) if timeout is not None else None,
            served=bool(item.get("served", True)),
        ))
    roster = Roster(agents, leader_handle=agents[0].handle, source=path)
    roster.base_dir = base
    return roster

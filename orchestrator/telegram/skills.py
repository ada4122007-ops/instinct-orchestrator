"""Tool skills: what each outside tool is for, and when the room reaches for it.

A soul is who an agent is; a skill is what a tool is for. The two are separate on
purpose: twenty tools are not twenty agents, and a tool the room cannot run yet is
still worth describing, because the leader's job is to pick the right one and say
plainly when it is not connected.

One file per tool, ``agents/skills/<id>.md``::

    ---
    id: napkin
    name: Napkin AI
    url: https://www.napkin.ai/
    what: turns a paragraph into a diagram or an infographic
    use_when: the owner wants an idea shown visually
    needs_from_user: the text or idea, and where the visual will be used
    execution: browser
    status: needs_connection
    api: none
    ---
    body: how to use it, and what to do while it is not connected

``execution`` is how the tool is actually driven - ``api``, ``browser``, ``cli`` or
``none`` when it only runs on the owner's own machine. ``status`` is the truth about
this room today: ``ready`` (a key is in place), ``needs_key``, ``needs_connection``
(a browser session or an account this room does not have), ``needs_owner_action``
(the key works but the owner has to accept terms or click something only he can), or
``owner_only``.

Nothing here invents a capability. A skill file is a description and a set of limits;
it never claims a tool works from the room when it does not.
"""
import os
import re

EXECUTIONS = ("api", "browser", "cli", "none")
STATUSES = (
    "needs_payment","ready", "needs_key", "needs_connection", "needs_owner_action",
            "owner_only")
REQUIRED = ("id", "name", "what", "use_when", "needs_from_user", "execution", "status")

ID_OK = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
_FRONT = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.S)


class SkillError(ValueError):
    pass


class Skill(object):
    __slots__ = ("id", "name", "url", "what", "use_when", "needs_from_user",
                 "execution", "status", "api", "body", "source")

    def __init__(self, id, name, what="", use_when="", needs_from_user="", execution="none",
                 status="needs_connection", url="", api="", body="", source=None):
        self.id = id
        self.name = name
        self.url = url
        self.what = what
        self.use_when = use_when
        self.needs_from_user = needs_from_user
        self.execution = execution
        self.status = status
        self.api = api
        self.body = body
        self.source = source

    @property
    def usable(self):
        """Whether this room can actually run the tool today."""
        return self.status == "ready"

    def line(self):
        """One line for the leader: enough to choose between tools, nothing more."""
        state = self.status if not self.usable else "ready"
        text = "%s (%s) [%s/%s]: %s" % (self.id, self.name, self.execution, state, self.what)
        if self.use_when:
            text += " Use when: %s." % self.use_when
        return text

    def prompt_text(self):
        """What the agent that has to use the tool is given."""
        head = "%s - %s" % (self.name, self.what)
        bits = [head]
        if self.use_when:
            bits.append("Use when: %s" % self.use_when)
        bits.append("How it runs: %s (%s)." % (self.execution, self.status))
        if self.api and self.api != "none":
            bits.append("API: %s" % self.api)
        if self.url:
            bits.append("Where: %s" % self.url)
        if self.needs_from_user:
            bits.append("Needs from the owner: %s" % self.needs_from_user)
        if self.body:
            bits.append("")
            bits.append(self.body.strip())
        return "\n".join(bits)

    def __repr__(self):
        return "<Skill %s %s/%s>" % (self.id, self.execution, self.status)


class Skills(object):
    """The skills directory, read once at start. A missing directory is empty, not an error."""

    def __init__(self, skills=(), source=None):
        self.skills = {}
        self.source = source
        for skill in skills:
            self.skills[skill.id] = skill

    def __len__(self):
        return len(self.skills)

    def __iter__(self):
        return iter(self.skills.values())

    def get(self, skill_id):
        return self.skills.get(str(skill_id or "").strip().lower().lstrip("@"))

    def resolve(self, value):
        """A name the model wrote -> a skill id, or None. Never a guess at a near miss."""
        key = str(value or "").strip().lower().lstrip("@")
        if not key:
            return None
        if key in self.skills:
            return key
        for skill in self.skills.values():
            if key == skill.name.strip().lower():
                return skill.id
        return None

    def describe(self):
        """The block the leader reads: one line per tool, in file order."""
        return "\n".join("- " + skill.line() for skill in self.skills.values())


def _fields(text, where):
    doc = {}
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            raise SkillError("%s: %r is not a 'key: value' line" % (where, line))
        key, value = line.split(":", 1)
        doc[key.strip().lower()] = value.strip()
    return doc


def parse(text, where="<skill>"):
    m = _FRONT.match(text.replace("\r\n", "\n"))
    if not m:
        raise SkillError("%s: no --- frontmatter ---" % where)
    doc = _fields(m.group(1), where)
    body = m.group(2).strip()
    for key in REQUIRED:
        if not doc.get(key):
            raise SkillError("%s: missing %r" % (where, key))
    skill_id = doc["id"].strip().lower()
    if not ID_OK.match(skill_id):
        raise SkillError("%s: bad id %r (a-z, 0-9, dashes)" % (where, skill_id))
    execution = doc["execution"].strip().lower()
    if execution not in EXECUTIONS:
        raise SkillError("%s: execution %r is not one of %s"
                         % (where, execution, list(EXECUTIONS)))
    status = doc["status"].strip().lower()
    if status not in STATUSES:
        raise SkillError("%s: status %r is not one of %s" % (where, status, list(STATUSES)))
    return Skill(id=skill_id, name=doc["name"], what=doc["what"], use_when=doc["use_when"],
                 needs_from_user=doc["needs_from_user"], execution=execution, status=status,
                 url=doc.get("url", ""), api=doc.get("api", ""), body=body, source=where)


def load(directory):
    """Read every ``*.md`` in the directory. A bad file is named, not skipped silently."""
    directory = os.path.abspath(directory)
    if not os.path.isdir(directory):
        return Skills(source=directory)
    found = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            raise SkillError("cannot read %s: %s" % (path, e))
        skill = parse(text, where=path)
        if skill.id != os.path.splitext(name)[0]:
            raise SkillError("%s: id %r does not match the file name" % (path, skill.id))
        found.append(skill)
    ids = {}
    for skill in found:
        if skill.id in ids:
            raise SkillError("two skills share the id %r" % (skill.id,))
        ids[skill.id] = skill
    return Skills(found, source=directory)

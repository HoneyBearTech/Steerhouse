"""The SSH keys a run would install, shown before it starts.

`ansible.posix.authorized_key` takes `key:` as key lines or a URL the target host fetches when
the run reaches the task (`https://github.com/{{ github_user }}.keys`). This reads the playbook
as a run would, finds those tasks in its plays (not in roles or included files), fills in `key:`
from the extra vars typed on the run form and the playbook's own `vars:`, and reads the keys:
literal lines on the spot, URLs through app.safe_fetch.

Filling in is done in Jinja's sandbox, never with Ansible's templating: no lookups, no globals,
no function or method calls, no template statements (`{% %}`), a handful of plain text filters,
and size limits on what goes in and comes out. Whatever can't be filled in that way (lookups,
inventory variables, facts, unknown filters, masked values) is reported, not guessed.
"""

import contextlib
import re
import string
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import yaml
from jinja2 import StrictUndefined, TemplateError, Undefined, meta, nodes
from jinja2.exceptions import SecurityError, TemplateAssertionError
from jinja2.sandbox import SandboxedEnvironment

from app import safe_fetch
from app.host_keys import KEY_TYPES, check_key
from app.scrub import REDACTED, _PlaybookLoader, _VaultText

HIDDEN = "[HIDDEN]"  # as app.routers.runs masks extra vars for people who may not read them
MASKS = (REDACTED, HIDDEN)
_VAULT_PREFIX = "$ANSIBLE_VAULT"

MODULES = frozenset(
    {
        "authorized_key",
        "ansible.posix.authorized_key",
        "ansible.builtin.authorized_key",
        "ansible.legacy.authorized_key",
    }
)
TASK_LISTS = ("pre_tasks", "tasks", "post_tasks", "handlers")
BLOCK_PARTS = ("block", "rescue", "always")
# Tasks that set variables a run would see before (or instead of) the playbook's own vars.
_SETS_FACTS = frozenset({"set_fact", "ansible.builtin.set_fact", "ansible.legacy.set_fact"})
_INCLUDES_VARS = frozenset(
    {"include_vars", "ansible.builtin.include_vars", "ansible.legacy.include_vars"}
)
# What a play may pull in that this preview doesn't read.
_NOT_READ = frozenset(
    {
        "include_tasks",
        "import_tasks",
        "include_role",
        "import_role",
        "include",
        "ansible.builtin.include_tasks",
        "ansible.builtin.import_tasks",
        "ansible.builtin.include_role",
        "ansible.builtin.import_role",
        "ansible.builtin.include",
    }
)

MAX_TEMPLATE_CHARS = 2048  # a `key:`, loop or variable text that holds a template
MAX_VALUE_CHARS = 16 * 1024  # any text filled in, and any result
MAX_NESTING = 5  # variables built from variables
MAX_INT_BITS = 256  # products of whole numbers
MAX_RENDERS = 300  # per preview
MAX_VALUES = 10_000  # values visited while filling in, per preview (YAML aliases can repeat)
MAX_TASKS_VISITED = 5000  # plays, tasks and blocks walked per preview (aliases can repeat them)
MAX_PLAYS = 100
MAX_MERGED = 10_000  # mapping entries YAML merge keys (<<) may copy while the playbook is read
MAX_BLOCK_DEPTH = 10
MAX_SOURCES = 50  # tasks (and loop items) and extra vars listed
MAX_LOOP_ITEMS = 20
MAX_URLS = 5
MAX_LITERAL_LINES = 100
MAX_COMMENT = 200
PREVIEW_SECONDS = 20.0
URL_SECONDS = safe_fetch.TIMEOUT_SECONDS
MAX_URL_CHARS = 2000
_NAME_CHARS = frozenset(string.ascii_letters + string.digits + "_")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_UNSUPPORTED_TYPES = {"ssh-dss": "DSA keys aren't supported"}
_CERT_SUFFIX = "-cert-v01@openssh.com"
_LOOKUPS = frozenset({"lookup", "query", "q"})


# ------------------------------------------------------------------ reading the playbook

TOO_LARGE = "The playbook is too large to preview fully."


class _TooMuchMerging(yaml.YAMLError):
    pass


class _PreviewLoader(_PlaybookLoader):
    """The playbook loader with a limit on what merge keys copy: each `<<: [*a, *a, ...]`
    copies the merged mappings' entries, so repeated merges of merges grow exponentially while
    the document is read. Aliases alone share what they point at and copy nothing."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self.merged = 0

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        for key_node, value_node in node.value:
            if key_node.tag != "tag:yaml.org,2002:merge":
                continue
            merged = value_node.value if isinstance(value_node, yaml.SequenceNode) else [value_node]
            for sub in merged:
                if isinstance(sub, yaml.MappingNode):
                    self.flatten_mapping(sub)  # in place: merging it again copies no more
                    self.merged += len(sub.value)
                    if self.merged > MAX_MERGED:
                        raise _TooMuchMerging("too many merged entries")
        super().flatten_mapping(node)  # counted before anything is copied


def _read_playbook(text: str) -> Any:
    return yaml.load(text, Loader=_PreviewLoader)  # noqa: S506 - SafeLoader subclass


class _Walk:
    """One budget for walking the playbook (plays, tasks, blocks; every pass over them),
    ended early by the preview's deadline."""

    def __init__(self, deadline: float, clock: Callable[[], float]) -> None:
        self.left = MAX_TASKS_VISITED
        self.deadline = deadline
        self.clock = clock
        self.stopped = False

    def step(self) -> bool:
        self.left -= 1
        if self.left < 0 or self.clock() >= self.deadline:
            self.stopped = True
        return not self.stopped


# ------------------------------------------------------------------ results


@dataclass
class Key:
    type: str
    fingerprint: str | None
    comment: str | None
    supported: bool = True
    note: str | None = None


@dataclass
class Source:
    """One task (or loop item, or extra var) and what it would install or remove."""

    origin: str  # "task" or "extra_vars"
    play: str | None = None
    task: str | None = None
    variable: str | None = None
    item: int | None = None  # 1-based, for a task with a loop
    removes: bool = False  # state: absent
    url: str | None = None
    # ok: keys read; depends: can't be known before the run; hidden: a masked value;
    # refused: the URL isn't fetched; failed: fetching or reading it failed.
    status: str = "ok"
    reason: str | None = None
    keys: list[Key] = field(default_factory=list)
    other_lines: int = 0  # lines that aren't keys: counted, never echoed
    truncated: bool = False
    # Unknown variables a `default` (or `is defined`) stood in for: the inventory may set them.
    defaults: list[str] = field(default_factory=list)


@dataclass
class Preview:
    sources: list[Source] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)  # contacted, redirects too (for the audit log)


class Unresolved(Exception):
    """A value that can't be filled in before the run. `hidden`: it is still masked."""

    def __init__(self, reason: str, *, hidden: bool = False, refused: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.hidden = hidden
        self.refused = refused  # filled in, but not as text: not fetched


NOT_TEXT = "its key isn't plain text (a list or mapping was filled in)"


def _depends(name: str) -> Unresolved:
    return Unresolved(f"depends on {name}")


# ------------------------------------------------------------------ the sandbox


class _TooBig(SecurityError):
    pass


class _NotText(Exception):
    """A list, mapping or bytes where text is expected: Ansible would write it out as Python
    text (`['a', 'b']`), which is never a key or a key URL."""


_CONTAINERS = (list, tuple, dict, set, frozenset, bytes, bytearray)


def _text(value: Any) -> str:
    if isinstance(value, _CONTAINERS):
        raise _NotText
    return str(value)  # an undefined value raises here


def _finalize(value: Any) -> Any:
    """Every `{{ }}` output passes here before it is written out."""
    if isinstance(value, _CONTAINERS):
        raise _NotText
    return value


def _lower(value: Any) -> str:
    return _text(value).lower()


def _upper(value: Any) -> str:
    return _text(value).upper()


def _trim(value: Any, chars: Any = None) -> str:
    return _text(value).strip(None if chars is None else _text(chars))


def _replace(value: Any, old: Any, new: Any, count: int | None = None) -> str:
    value, old, new = _text(value), _text(old), _text(new)
    # A negative count replaces every occurrence, like none.
    hits = value.count(old) if count is None or count < 0 else min(value.count(old), count)
    if len(value) + hits * (len(new) - len(old)) > MAX_VALUE_CHARS:
        raise _TooBig("the result is too long")
    return value.replace(old, new) if count is None else value.replace(old, new, count)


def _join(value: Any, separator: Any = "") -> str:
    items = [_text(item) for item in (value if isinstance(value, (list, tuple)) else _text(value))]
    separator = _text(separator)
    if sum(map(len, items)) + len(separator) * max(len(items) - 1, 0) > MAX_VALUE_CHARS:
        raise _TooBig("the result is too long")
    return separator.join(items)


def _string(value: Any) -> str:
    text = _text(value)
    if len(text) > MAX_VALUE_CHARS:
        raise _TooBig("the result is too long")
    return text


class _Missing(StrictUndefined):
    """A variable the preview doesn't know (not in the extra vars or the playbook's vars).
    `default` and `is defined` may stand in for it, and it is noted; any other use means the
    key depends on it."""

    def _fail_with_undefined_error(self, *_args: Any, **_kwargs: Any) -> Any:
        raise _depends(str(self._undefined_name))

    def noted(self) -> None:
        self.__dict__["_notes"].add(str(self._undefined_name))


# Jinja binds its operators to the base class's failure: point every one of them at ours.
for _cls in (Undefined, StrictUndefined):
    for _attr, _value in vars(_cls).items():
        if _value is Undefined._fail_with_undefined_error:
            setattr(_Missing, _attr, _Missing._fail_with_undefined_error)


def _missing(name: str, notes: set[str]) -> _Missing:
    value = _Missing(name=name)
    value.__dict__["_notes"] = notes
    return value


def _note(value: Any) -> None:
    if isinstance(value, _Missing):
        value.noted()


def _default(value: Any, default_value: Any = "", boolean: bool = False) -> Any:
    _note(value)
    if isinstance(value, Undefined) or (boolean and not value):
        return default_value
    return value


def _defined(value: Any) -> bool:
    _note(value)
    return not isinstance(value, Undefined)


def _check_product(left: Any, right: Any) -> None:
    """`*` only for numbers within MAX_INT_BITS and text or lists within MAX_VALUE_CHARS."""
    if isinstance(left, _Missing) or isinstance(right, _Missing):
        return  # using it fails with "depends on <name>"
    numbers = (int, float)
    if isinstance(left, numbers) and isinstance(right, numbers):
        whole = isinstance(left, int) and isinstance(right, int)
        if whole and abs(left).bit_length() + abs(right).bit_length() > MAX_INT_BITS:
            raise _TooBig("the number is too large")
        return
    for seq, times in ((left, right), (right, left)):
        if isinstance(seq, (str, list)) and isinstance(times, int):
            if len(seq) * max(times, 0) > MAX_VALUE_CHARS:
                raise _TooBig("the result is too long")
            return
    raise SecurityError("* is only for numbers, text and lists")


class _Sandbox(SandboxedEnvironment):
    """Jinja's sandbox, narrowed further: no globals, no calls, attribute access only to dict
    keys, no `**` or `%`, and `*` only within the size limit."""

    intercepted_binops = frozenset({"*", "**", "%", "+"})

    def call_binop(self, context, operator, left, right):
        if operator in ("**", "%"):
            raise SecurityError(f"the {operator} operator isn't allowed")
        if operator == "*":
            _check_product(left, right)
        result = super().call_binop(context, operator, left, right)
        if isinstance(result, (str, bytes, list, tuple)) and len(result) > MAX_VALUE_CHARS:
            raise _TooBig("the result is too long")
        return result

    def getattr(self, obj, attribute):
        if isinstance(obj, _Missing):
            return obj  # still "depends on <name>" when used
        if isinstance(obj, dict) and attribute in obj:
            return obj[attribute]
        return self.undefined(obj=obj, name=attribute)

    def getitem(self, obj, argument):
        if isinstance(obj, _Missing):
            return obj
        if isinstance(obj, dict) and isinstance(argument, (str, int)) and argument in obj:
            return obj[argument]
        if isinstance(obj, (list, str)) and isinstance(argument, (int, slice)):
            with contextlib.suppress(IndexError, TypeError, ValueError):
                return obj[argument]
        return self.undefined(obj=obj, name=str(argument)[:60])

    def call(self, *_args, **_kwargs):
        raise SecurityError("calls aren't allowed")


def _environment() -> _Sandbox:
    env = _Sandbox(undefined=StrictUndefined, autoescape=False, finalize=_finalize)
    env.globals.clear()
    env.filters = {
        "default": _default,
        "d": _default,
        "lower": _lower,
        "upper": _upper,
        "trim": _trim,
        "string": _string,
        "replace": _replace,
        "join": _join,
    }
    env.tests = {
        "defined": _defined,
        "undefined": lambda value: not _defined(value),
        "none": lambda value: value is None,
    }
    return env


_ENV = _environment()


def _templated(text: str) -> bool:
    return "{{" in text or "{%" in text or "{#" in text


def _masked(text: str) -> bool:
    return any(mask in text for mask in MASKS)


def _vaulted(text: str) -> bool:
    return isinstance(text, _VaultText) or text.lstrip().startswith(_VAULT_PREFIX)


# ------------------------------------------------------------------ variables


@dataclass
class _Budget:
    """How much filling in one preview may do, shared by every task."""

    renders: int = MAX_RENDERS
    values: int = MAX_VALUES


class _Scope:
    """Variables as a task sees them, highest precedence first: extra vars, the loop item,
    the task's vars, its blocks' vars (innermost first), the play's vars. `shadowed`: names
    something the preview doesn't read may set first (set_fact, register); with
    `everything_shadowed` (include_vars in the play) only extra vars are trusted. `defaults`
    collects the unknown names a `default` stood in for."""

    def __init__(
        self,
        layers: list[dict],
        extra_vars: dict,
        shadowed: frozenset[str],
        everything_shadowed: bool,
        budget: _Budget,
        defaults: set[str] | None = None,
    ) -> None:
        self.layers = layers
        self.extra_vars = extra_vars
        self.shadowed = shadowed
        self.everything_shadowed = everything_shadowed
        self.budget = budget
        self.defaults = defaults if defaults is not None else set()

    def with_layer(self, layer: dict) -> "_Scope":
        return _Scope(
            [layer, *self.layers],
            self.extra_vars,
            self.shadowed,
            self.everything_shadowed,
            self.budget,
            self.defaults,
        )

    def tracking(self) -> "_Scope":
        """The same scope noting defaults in a set of its own (one per task or loop item)."""
        return _Scope(
            self.layers, self.extra_vars, self.shadowed, self.everything_shadowed, self.budget
        )

    def lookup(self, name: str, stack: tuple[str, ...], *, lazy: bool = False) -> Any:
        """The variable's value, filled in. Unknown: "depends on <name>", or with `lazy` a
        _Missing that `default` and `is defined` may still handle."""
        if name in stack:
            raise Unresolved(f"{name} refers to itself")
        if len(stack) >= MAX_NESTING:
            raise Unresolved(f"{name} is built from too many other variables")
        if name in _LOOKUPS:
            raise Unresolved("depends on a lookup, which only the run can do")
        if name in self.extra_vars:
            value = self.extra_vars[name]
        else:
            if self.everything_shadowed or name in self.shadowed:
                raise _depends(name)
            for layer in self.layers:
                if name in layer:
                    value = layer[name]
                    break
            else:
                if lazy:
                    return _missing(name, self.defaults)
                raise _depends(name)
        return self.fill(value, name, (*stack, name))

    def fill(self, value: Any, name: str | None, stack: tuple[str, ...], depth: int = 0) -> Any:
        """`value` with every template text in it filled in."""
        what = name or "a value"
        self.budget.values -= 1
        if self.budget.values < 0:
            raise Unresolved(f"{what} is too large to preview")
        if depth > MAX_NESTING:
            raise Unresolved(f"{what} is nested too deeply to preview")
        if isinstance(value, str):
            if _vaulted(value):
                raise Unresolved(f"{what} is encrypted with Ansible Vault")
            if _masked(value):
                raise Unresolved(f"{what} is hidden: retype it to preview", hidden=True)
            if len(value) > MAX_VALUE_CHARS:
                raise Unresolved(f"{what} is too long to preview")
            return self.render(value, stack) if _templated(value) else value
        if isinstance(value, list):
            return [self.fill(v, name, stack, depth + 1) for v in value[:100]]
        if isinstance(value, dict):
            return {
                str(k): self.fill(v, name, stack, depth + 1) for k, v in list(value.items())[:100]
            }
        return value

    def render(self, text: str, stack: tuple[str, ...] = ()) -> str:
        if len(text) > MAX_TEMPLATE_CHARS:
            raise Unresolved("its template is too long to fill in")
        if "{%" in text:
            raise Unresolved("uses a template statement ({% %}), which the preview doesn't run")
        self.budget.renders -= 1
        if self.budget.renders < 0:
            raise Unresolved("the playbook needs too much filling in to preview")
        try:
            tree = _ENV.parse(text)
            for call in tree.find_all(nodes.Call):
                if isinstance(call.node, nodes.Name) and call.node.name in _LOOKUPS:
                    raise Unresolved("depends on a lookup, which only the run can do")
                raise Unresolved("calls a function, which the preview doesn't run")
            for concat in tree.find_all(nodes.Concat):  # `~` writes out its parts as text too
                concat.nodes = [
                    nodes.Filter(part, "string", [], [], None, None, lineno=part.lineno)
                    for part in concat.nodes
                ]
            template = _ENV.from_string(tree)  # unknown filters and tests are refused here
            names = sorted(meta.find_undeclared_variables(tree))
            context = {name: self.lookup(name, stack, lazy=True) for name in names}
            result = template.render(context)
        except Unresolved:
            raise
        except TemplateAssertionError as exc:
            raise Unresolved(_assertion(exc)) from None
        except _TooBig:
            raise Unresolved("the filled-in text would be too long") from None
        except _NotText:
            raise Unresolved(NOT_TEXT, refused=True) from None
        except TemplateError:
            raise Unresolved("can't be filled in before the run") from None
        except (ArithmeticError, ValueError, TypeError, LookupError, RecursionError):
            raise Unresolved("can't be filled in before the run") from None
        if len(result) > MAX_VALUE_CHARS:
            raise Unresolved("the filled-in text would be too long")
        if _templated(result):
            raise Unresolved("can't be filled in before the run: it still holds a template")
        if _masked(result):
            raise Unresolved("holds a hidden value: retype it to preview", hidden=True)
        return result

    def native(self, value: Any) -> Any:
        """A loop's list: given in the playbook, or a whole `{{ name }}` naming a list."""
        if isinstance(value, str):
            name = _plain_name(value)
            if name is None:
                raise Unresolved("its loop is built by a template the preview doesn't run")
            return self.lookup(name, ())
        return self.fill(value, None, ())


def _plain_name(text: str) -> str | None:
    """`name` for a text that is just `{{ name }}` (plain string checks, no pattern)."""
    text = text.strip()
    if len(text) > 200 or not (text.startswith("{{") and text.endswith("}}")):
        return None
    name = text[2:-2].strip()
    if name and not name[0].isdigit() and set(name) <= _NAME_CHARS:
        return name
    return None


def _keys_url(text: str) -> bool:
    """An `https://...keys` URL written as a value of its own (plain string checks)."""
    return (
        len("https://.keys") < len(text) <= MAX_URL_CHARS
        and text[:8].lower() == "https://"
        and text[-5:].lower() == ".keys"
        and not any(char.isspace() for char in text)
    )


# Only on Jinja's own error text, with a bounded repeat.
_FILTER = re.compile(r"No (filter|test) named '([^']{1,60})'")


def _assertion(exc: TemplateAssertionError) -> str:
    if found := _FILTER.search(str(exc)):
        return f"depends on the {found.group(1)} {found.group(2)}, which the preview doesn't run"
    return "can't be filled in before the run"


# ------------------------------------------------------------------ the playbook


def _module_of(task: dict) -> tuple[str | None, Any]:
    """The module a task calls and its arguments."""
    for name in MODULES:
        if name in task:
            return name, task[name]
    for key in ("action", "local_action"):
        action = task.get(key)
        if isinstance(action, dict) and action.get("module") in MODULES:
            return action["module"], {k: v for k, v in action.items() if k != "module"}
        parts = action.split(None, 1) if isinstance(action, str) else []
        if parts and parts[0] in MODULES:
            return parts[0], parts[1] if len(parts) > 1 else {}
    return None, None


def _arguments(args: Any, task: dict) -> dict | None:
    if isinstance(args, str):
        from ansible.errors import AnsibleError
        from ansible.parsing.splitter import parse_kv

        try:
            args = parse_kv(args)
        except (AnsibleError, ValueError):
            return None
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None
    extra = task.get("args")
    return {**extra, **args} if isinstance(extra, dict) else args


def _walk(
    tasks: Any, blocks: list[dict], depth: int, walk: _Walk
) -> Iterator[tuple[dict, list[dict]]]:
    """Every task in `tasks` with the vars of the blocks around it (innermost first)."""
    if not isinstance(tasks, list) or depth > MAX_BLOCK_DEPTH:
        return
    for task in tasks:
        if not walk.step():
            return
        if not isinstance(task, dict):
            continue
        if any(part in task for part in BLOCK_PARTS):
            block_vars = task.get("vars") if isinstance(task.get("vars"), dict) else {}
            for part in BLOCK_PARTS:
                yield from _walk(task.get(part), [block_vars, *blocks], depth + 1, walk)
        else:
            yield task, blocks


def _play_tasks(play: dict, walk: _Walk) -> Iterator[tuple[dict, list[dict]]]:
    for part in TASK_LISTS:
        yield from _walk(play.get(part), [], 0, walk)


def _shadowing(play: dict, walk: _Walk) -> tuple[frozenset[str], bool, bool]:
    """Names set by set_fact or register in the play; whether it includes vars files; whether
    it pulls in tasks or roles the preview doesn't read."""
    names: set[str] = set()
    includes_vars = False
    not_read = bool(play.get("roles"))
    for task, _ in _play_tasks(play, walk):
        if isinstance(task.get("register"), str):
            names.add(task["register"])
        for key, value in task.items():
            if key in _SETS_FACTS and isinstance(value, dict):
                names.update(str(k) for k in value)
            elif key in _SETS_FACTS:
                includes_vars = True  # key=value text: names unknown
            if key in _INCLUDES_VARS:
                includes_vars = True
            if key in _NOT_READ:
                not_read = True
    return frozenset(names), includes_vars, not_read


def _name(value: Any, fallback: str) -> str:
    if isinstance(value, str) and value.strip():
        return _CONTROL.sub("", value.strip())[:200]
    return fallback


@dataclass
class _Found:
    source: Source
    key_text: str | None = None


class _Collector:
    def __init__(self, extra_vars: dict, walk: _Walk) -> None:
        self.extra_vars = extra_vars
        self.found: list[_Found] = []
        self.notes: list[str] = []
        self.budget = _Budget()
        self.walk = walk
        self.more = False
        # What earlier plays may have set: facts and included vars last for the rest of the run.
        self.set_before: set[str] = set()
        self.unknown_before = False  # include_vars, or tasks the preview doesn't read

    def add(self, found: _Found) -> None:
        if len(self.found) >= MAX_SOURCES:
            self.more = True
            return
        self.found.append(found)

    def play(self, play: dict, number: int) -> None:
        if not self.walk.step():
            return
        if "import_playbook" in play or "ansible.builtin.import_playbook" in play:
            self.note("Playbooks it imports aren't read.")
            self.unknown_before = True
            return
        play_name = _name(play.get("name"), f"Play {number}")
        shadowed, includes_vars, not_read = _shadowing(play, self.walk)
        if self.walk.stopped:
            return  # not every set_fact of this play was seen: none of its tasks are read
        if not_read:
            self.note("Tasks in roles and included files aren't read.")
        play_vars = play.get("vars") if isinstance(play.get("vars"), dict) else {}
        # vars_files, vars_prompt, role vars and facts (set in tasks the preview doesn't read,
        # here or in an earlier play) outrank the play's own vars.
        trusted_play_vars = not (
            any(play.get(k) for k in ("vars_files", "vars_prompt", "roles"))
            or not_read
            or self.unknown_before
        )
        scope = _Scope(
            [play_vars] if trusted_play_vars else [],
            self.extra_vars,
            shadowed | self.set_before,
            includes_vars or self.unknown_before,
            self.budget,
        )
        self.set_before |= shadowed
        self.unknown_before = self.unknown_before or includes_vars or not_read
        task_number = 0
        for task, blocks in _play_tasks(play, self.walk):
            if self.more:
                return  # the list is full
            task_number += 1
            module, args = _module_of(task)
            if module is None:
                continue
            task_vars = task.get("vars") if isinstance(task.get("vars"), dict) else {}
            task_scope = scope
            for layer in reversed([task_vars, *blocks]):
                task_scope = task_scope.with_layer(layer)
            label = _name(task.get("name"), f"task {task_number}")
            self.task(task, args, play_name, label, task_scope)

    def task(self, task: dict, args: Any, play: str, name: str, scope: _Scope) -> None:
        def source(**extra: Any) -> Source:
            return Source(origin="task", play=play, task=name, **extra)

        arguments = _arguments(args, task)
        if arguments is None:
            self.add(_Found(source(status="depends", reason="its arguments can't be read")))
            return
        loop = None
        loop_key = next((k for k in task if k == "loop" or k.startswith("with_")), None)
        if loop_key not in (None, "loop", "with_items", "with_list"):
            self.add(_Found(source(status="depends", reason=f"uses {loop_key}")))
            return
        if loop_key is not None:
            try:
                loop = scope.native(task[loop_key])
            except Unresolved as exc:
                self.add(_Found(_unresolved(source(), exc)))
                return
            if not isinstance(loop, list):
                self.add(_Found(source(status="depends", reason="its loop isn't a list")))
                return
            if loop_key == "with_items":  # flattened one level
                loop = [x for item in loop for x in (item if isinstance(item, list) else [item])]
        control = task.get("loop_control") if isinstance(task.get("loop_control"), dict) else {}
        loop_var = control.get("loop_var") if isinstance(control.get("loop_var"), str) else "item"

        items: list[tuple[int | None, _Scope]] = [(None, scope)]
        if loop is not None:
            if len(loop) > MAX_LOOP_ITEMS:
                self.note(f"Only the first {MAX_LOOP_ITEMS} items of a loop are shown.")
            items = [
                (index, scope.with_layer({loop_var: value}))
                for index, value in enumerate(loop[:MAX_LOOP_ITEMS], start=1)
            ]
        for index, item_scope in items:
            self.add(self.item(arguments, source(item=index), item_scope))

    def item(self, arguments: dict, src: Source, scope: _Scope) -> _Found:
        scope = scope.tracking()
        found = self._item(arguments, src, scope)
        if found.source.status == "ok":
            found.source.defaults = sorted(scope.defaults)[:20]
        return found

    def _item(self, arguments: dict, src: Source, scope: _Scope) -> _Found:
        try:
            state = scope.fill(arguments.get("state", "present"), "state", ())
            if state not in ("present", "absent"):
                raise Unresolved("its state isn't present or absent")
            src.removes = state == "absent"
            key = arguments.get("key")
            if key is None:
                raise Unresolved("it has no key")
            key = scope.fill(key, "key", ())
        except Unresolved as exc:
            return _Found(_unresolved(src, exc))
        if not isinstance(key, str):
            src.status, src.reason = "refused", NOT_TEXT
            return _Found(src)
        key = key.strip()
        if key.startswith("http"):
            if len(key) > MAX_URL_CHARS:  # never fetch a cut-off address
                src.status, src.reason = (
                    "refused",
                    f"its key URL is over {MAX_URL_CHARS} characters",
                )
                return _Found(src)
            src.url = key
            return _Found(src)
        return _Found(src, key)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


def _unresolved(src: Source, exc: Unresolved) -> Source:
    src.status = "hidden" if exc.hidden else "refused" if exc.refused else "depends"
    src.reason = exc.reason
    return src


# ------------------------------------------------------------------ key lines


def _split_options(line: str) -> tuple[str, str]:
    """An authorized_keys line's options (which may quote spaces) and the rest."""
    quoted = False
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif char in " \t" and not quoted:
            return line[:index], line[index:].strip()
    return line, ""


def _comment(text: str) -> str | None:
    text = _CONTROL.sub("", text).strip()
    return text[:MAX_COMMENT] or None


def parse_key_line(line: str) -> Key | None:
    """A key from an authorized_keys line ([options] type key [comment]), or None if the
    line isn't one."""
    parts = line.split(None, 2)
    options = ""
    if parts and not _is_type(parts[0]):
        options, rest = _split_options(line)
        parts = rest.split(None, 2)
    if len(parts) < 2 or not _is_type(parts[0]):
        return None
    key_type, key_b64 = parts[0], parts[1]
    comment = _comment(parts[2]) if len(parts) > 2 else None
    option_names = {opt.split("=", 1)[0].strip().lower() for opt in _option_list(options)}
    if "cert-authority" in option_names:
        return Key(key_type, None, comment, False, "cert-authority lines aren't supported")
    if key_type in _UNSUPPORTED_TYPES:
        return Key(key_type, None, comment, False, _UNSUPPORTED_TYPES[key_type])
    if key_type.endswith(_CERT_SUFFIX):
        return Key(key_type, None, comment, False, "certificates aren't supported")
    try:
        fingerprint = check_key(key_type, key_b64)
    except ValueError:
        return None
    return Key(key_type, fingerprint, comment)


def _is_type(word: str) -> bool:
    return (
        word in KEY_TYPES
        or word in _UNSUPPORTED_TYPES
        or (word.endswith(_CERT_SUFFIX) and len(word) < 80 and word.isascii())
    )


def _option_list(options: str) -> list[str]:
    found, current, quoted, escaped = [], [], False, False
    for char in options:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif char == "," and not quoted:
            found.append("".join(current))
            current = []
            continue
        current.append(char)
    if current:
        found.append("".join(current))
    return found


def read_key_lines(text: str, src: Source, max_lines: int = MAX_LITERAL_LINES) -> None:
    """Fills `src` with the keys in `text`; blank and # lines skipped, other lines counted."""
    lines = text.splitlines()
    if len(lines) > max_lines:
        src.truncated = True
    for raw in lines[:max_lines]:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key = parse_key_line(line)
        if key is None:
            src.other_lines += 1
        else:
            src.keys.append(key)


# ------------------------------------------------------------------ the preview


def _extra_var_urls(extra_vars: dict) -> Iterator[tuple[str, str]]:
    for name, value in extra_vars.items():
        values = value if isinstance(value, list) else [value]
        for item in values[:MAX_LOOP_ITEMS]:
            if isinstance(item, str) and _keys_url(item.strip()):
                yield str(name), item.strip()


def preview(
    playbook_text: str,
    extra_vars: dict,
    *,
    fetch: Callable[..., safe_fetch.Page] = safe_fetch.get_text,
    clock: Callable[[], float] = time.monotonic,
) -> Preview:
    """The keys the playbook's authorized_key tasks would install or remove (see the module
    docstring). Never raises for what the playbook or the extra vars hold."""
    result = Preview()
    # One limit for everything: reading and walking the playbook, filling in and fetching.
    preview_deadline = clock() + PREVIEW_SECONDS
    try:
        data = _read_playbook(playbook_text)
    except _TooMuchMerging:
        result.notes.append(TOO_LARGE)
        return result
    except (yaml.YAMLError, RecursionError):  # too deep to parse = unparsable
        result.notes.append("The playbook couldn't be read as YAML.")
        return result
    walk = _Walk(preview_deadline, clock)
    collector = _Collector(extra_vars, walk)
    if isinstance(data, list):
        for number, play in enumerate(data, start=1):
            if number > MAX_PLAYS:
                walk.stopped = True
            if walk.stopped or collector.more:
                break
            if isinstance(play, dict):
                collector.play(play, number)
        if walk.stopped:
            collector.note(TOO_LARGE)
    elif data is not None:
        result.notes.append("The playbook isn't a list of plays.")
        return result

    covered = {found.source.url for found in collector.found if found.source.url}
    for name, url in _extra_var_urls(extra_vars):
        if url not in covered:
            covered.add(url)
            collector.add(_Found(Source(origin="extra_vars", variable=name[:200], url=url)))
    if collector.more:
        collector.note(f"Only the first {MAX_SOURCES} are shown.")

    pages: dict[str, safe_fetch.Page | Exception] = {}
    for found in collector.found:
        src = found.source
        if src.status != "ok":
            continue
        if found.key_text is not None:
            read_key_lines(found.key_text, src)
            continue
        if src.url is None:
            continue
        if src.url not in pages:
            if len(pages) >= MAX_URLS:
                src.status = "refused"
                src.reason = f"not fetched: at most {MAX_URLS} addresses per preview"
                continue
            pages[src.url] = _fetch(src.url, preview_deadline, fetch, clock, result.hosts)
        page = pages[src.url]
        if isinstance(page, Exception):
            refused = isinstance(page, safe_fetch.DestinationError)
            src.status = "refused" if refused else "failed"
            src.reason = str(page)
            continue
        read_key_lines(page.text, src, max_lines=safe_fetch.MAX_LINES)
        src.truncated = src.truncated or page.truncated
    result.sources = [found.source for found in collector.found]
    result.notes.extend(collector.notes)
    return result


def _fetch(
    url: str,
    preview_deadline: float,
    fetch: Callable[..., safe_fetch.Page],
    clock: Callable[[], float],
    hosts: list[str],
) -> safe_fetch.Page | Exception:
    if clock() >= preview_deadline:
        return safe_fetch.FetchFailed(safe_fetch.TOO_SLOW)
    try:
        return fetch(url, deadline=min(preview_deadline, clock() + URL_SECONDS), contacted=hosts)
    except (safe_fetch.DestinationError, safe_fetch.FetchFailed) as exc:
        return exc
    except ValueError:  # a URL that can't be split or built
        return safe_fetch.DestinationError(safe_fetch.NOT_REACHABLE)

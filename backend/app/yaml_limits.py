"""YAML from untrusted places (playbooks, a repository's vars files, Galaxy requirements,
inventory source settings, lint settings) read with a limit on what merge keys copy.

A merge key (`<<: *base`, or `<<: [*a, *b]`) copies the merged mappings' entries into the
mapping while the document is read, so a small file whose mappings merge mappings that merge
others makes the reader copy millions of entries, holding the GIL all the while. Aliases alone
share what they point at and copy nothing. This loader counts the entries each merge would copy
before copying them and refuses the file past a limit (per document of a stream); a mapping that
merges itself (directly or through other mappings) is refused the same way. Both refusals are a
yaml.YAMLError with a fixed message that never quotes the file. A merge value that isn't a
mapping gets PyYAML's own error, the same one as without the limit. safe_load also turns the
RecursionError of a file nested too deeply into a yaml.YAMLError (NestedTooDeeply), so readers
that handle YAML errors handle that too.

CBoundedLoader is the same loader reading with libyaml's parser, as Ansible does (secret
collection, app.scrub, reads files with it to read them as Ansible does).

The number of values read makes reading slow more than the size does, so a reader built with
counting() also counts the values it reads on a YamlValues and stops past a limit
(MAX_YAML_VALUES): secret collection (app.scrub) and saving a playbook (app.routers.playbooks)
read with one.

Only the standard library and yaml: the check's own process (app.run_worker) imports it.
"""

from typing import Any

import yaml
from yaml.composer import Composer
from yaml.constructor import SafeConstructor
from yaml.resolver import Resolver

MAX_MERGED = 100_000  # mapping entries merge keys may copy while one document is read
REFUSED = "too many YAML merge keys"  # for reasons naming the file: "<file> ... : REFUSED"
_MERGE_TAG = "tag:yaml.org,2002:merge"

# The YAML values one reading may read, in all: each single value (a key too), list,
# key/value map and `*alias` reference. For secret collection, across the playbook, each vars
# file and each whole-file vault's content of one run or check; for saving a playbook, in the
# playbook. Reading costs about 11-14 microseconds a short value with libyaml (the number of
# values, more than the size, makes reading slow), and a file can hold one every two bytes:
# the byte limits on vars files (app.git_sync) alone let reading take most of a job's
# preparation time (app.vault.PREPARE_SECONDS). About one and a half times what the byte
# limits allow of ordinary content; real repositories hold a small fraction of it.
MAX_YAML_VALUES = 250_000


class TooMuchMerging(yaml.YAMLError):
    """The file's merge keys would copy too many entries, or a mapping merges itself."""


class NestedTooDeeply(yaml.YAMLError):
    """The file nests deeper than Python's recursion limit lets the reader go."""


class BoundedLoader(yaml.SafeLoader):
    """SafeLoader with the merge limit (`max_merged` entries per document)."""

    max_merged = MAX_MERGED

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self._reset()

    def _reset(self) -> None:
        # Per document: a document's nodes may be freed once it is read, and their ids reused.
        self.merged = 0
        self._checked: dict[int, list] = {}  # mapping id: [its merge values, how many checked]
        self._active: set[int] = set()  # mappings being flattened (a merge back into one loops)
        self._flat: set[int] = set()  # mappings already flattened (no merge keys left)

    def construct_document(self, node: yaml.Node) -> Any:
        self._reset()
        try:
            return super().construct_document(node)
        finally:
            self._reset()

    def _merge_state(self, node: yaml.MappingNode) -> list:
        state = self._checked.get(id(node))
        if state is None:
            state = [[value for key, value in node.value if key.tag == _MERGE_TAG], 0]
            self._checked[id(node)] = state
        return state

    def _check_merges(self, node: yaml.MappingNode) -> None:
        """PyYAML's own error for a merge value that isn't a mapping (or a list of them), for
        the first one its flatten_mapping would meet: each merge key once, in order, nested
        ones first, as it deletes each before going into it. Nothing is counted or copied.
        A walk with its own stack, so a long chain of merges uses no Python stack."""
        # [mapping, its merge state, the list being gone through or None, the next item in it]
        stack: list[list] = [[node, self._merge_state(node), None, 0]]
        while stack:
            frame = stack[-1]
            mapping, state, sequence, item = frame
            if sequence is not None:
                if item < len(sequence.value):
                    sub = sequence.value[item]
                    frame[3] += 1
                    if not isinstance(sub, yaml.MappingNode):
                        raise yaml.constructor.ConstructorError(
                            "while constructing a mapping",
                            mapping.start_mark,
                            f"expected a mapping for merging, but found {sub.id}",
                            sub.start_mark,
                        )
                    stack.append([sub, self._merge_state(sub), None, 0])
                else:
                    frame[2] = None
                continue
            values = state[0]
            if state[1] == len(values):
                stack.pop()
                continue
            value = values[state[1]]
            state[1] += 1  # shared by every visit, as PyYAML deletes each merge key it meets
            if isinstance(value, yaml.MappingNode):
                stack.append([value, self._merge_state(value), None, 0])
            elif isinstance(value, yaml.SequenceNode):
                frame[2], frame[3] = value, 0
            else:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    mapping.start_mark,
                    f"expected a mapping or list of mappings for merging, but found {value.id}",
                    value.start_mark,
                )

    def _enter(self, node: yaml.MappingNode) -> list:
        self._active.add(id(node))
        merged = []
        for key_node, value_node in node.value:
            if key_node.tag == _MERGE_TAG:
                if isinstance(value_node, yaml.SequenceNode):
                    merged.extend(value_node.value)
                else:
                    merged.append(value_node)
        return [node, merged, 0]

    def _count(self, sub: yaml.MappingNode) -> None:
        # An empty mapping counts too: every merge key costs the reader some work.
        self.merged += max(len(sub.value), 1)
        if self.merged > self.max_merged:
            raise TooMuchMerging("too many merged YAML entries")

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        """Flattens the mappings `node` merges, deepest first, each before it is counted, then
        `node`. Each one is flattened in place, so merging it again copies no more, and
        PyYAML's own flatten_mapping, called on a mapping only once all it merges are flat,
        never goes deeper. A walk with its own stack: a long chain of merges uses no Python
        stack."""
        # Nodes live as long as their document is read, so their ids stay theirs till then.
        if id(node) in self._flat:
            return
        if id(node) in self._active:
            raise TooMuchMerging("a YAML mapping merges itself")
        self._check_merges(node)  # every merge value below is a mapping or a list of them
        stack = [self._enter(node)]  # [mapping, the mappings it merges, the next one]
        try:
            while stack:
                frame = stack[-1]
                mapping, merged, item = frame
                if item < len(merged):
                    sub = merged[item]
                    if id(sub) in self._flat:
                        frame[2] += 1
                        self._count(sub)
                    elif id(sub) in self._active:
                        raise TooMuchMerging("a YAML mapping merges itself")
                    else:
                        stack.append(self._enter(sub))  # counted once it is flat
                    continue
                super().flatten_mapping(mapping)  # counted before anything is copied
                self._active.discard(id(mapping))
                self._flat.add(id(mapping))
                stack.pop()
                if stack:
                    stack[-1][2] += 1
                    self._count(mapping)
        finally:
            for frame in stack:
                self._active.discard(id(frame[0]))


if yaml.__with_libyaml__:
    from yaml.cyaml import CParser

    class CBoundedLoader(CParser, BoundedLoader):
        """BoundedLoader with libyaml's parser (CParser), which Ansible reads files with when
        PyYAML has libyaml (ansible.module_utils.common.yaml.HAS_LIBYAML): it accepts what
        PyYAML's own parser accepts and more (a tab inside `{ ... }`, for one). The nodes are
        still composed by PyYAML's Composer, in Python, from libyaml's events: libyaml's own
        composer recurses in C with no limit, and a file nested 100,000 deep crashed the
        process. Python's recursion limit stops this one (RecursionError) before libyaml reads
        any deeper, the way it stops BoundedLoader."""

        def __init__(self, stream: Any) -> None:
            CParser.__init__(self, stream)
            Composer.__init__(self)
            SafeConstructor.__init__(self)
            Resolver.__init__(self)
            self._reset()

        # CParser's own, which compose in C, replaced by the Composer's.
        check_node = Composer.check_node
        get_node = Composer.get_node
        get_single_node = Composer.get_single_node

else:  # pragma: no cover - PyYAML without libyaml: Ansible then reads with PyYAML's own parser
    CBoundedLoader = BoundedLoader  # type: ignore[misc,assignment]


class TooManyValues(Exception):
    """Reading passed the YAML value limit (YamlValues). Neither a yaml.YAMLError nor a
    ValueError: those mean a file that isn't YAML or holds a value that can't be read, and
    this one must never count as either."""


class YamlValues:
    """The YAML values one reading reads, counted as each is read (counting()): TooManyValues
    as soon as more than `limit` (MAX_YAML_VALUES when None) have been read, so reading stops
    there instead of finishing the file. One for each secret collection, like its
    app.vault.VaultChecks, and one for each playbook saved: never shared between runs, checks
    or requests."""

    def __init__(self, limit: int | None = None) -> None:
        self.limit = MAX_YAML_VALUES if limit is None else limit
        self.count = 0

    def add(self) -> None:
        self.count += 1
        if self.count > self.limit:
            raise TooManyValues


# What each value read is to the reader: one of these events (an `*alias` reference too).
_VALUE_EVENTS = (
    yaml.ScalarEvent,
    yaml.SequenceStartEvent,
    yaml.MappingStartEvent,
    yaml.AliasEvent,
)


def counting(base: type[BoundedLoader]) -> type[BoundedLoader]:
    """`base` counting each value it reads on the YamlValues it is given, which it can't be
    built without: as the Composer takes each value's event, before the value is built, so a
    file stops being read once the count passes the limit. Counted in get_event, not in a
    wrapper of compose_node: that would add a Python frame for each level of nesting and lower
    how deep a file may nest before it is refused."""

    class Counting(base):  # type: ignore[valid-type,misc]
        def __init__(self, stream: Any, values: YamlValues) -> None:
            self._yaml_values = values
            super().__init__(stream)

        def get_event(self) -> Any:
            event = super().get_event()
            if isinstance(event, _VALUE_EVENTS):
                self._yaml_values.add()
            return event

    Counting.__name__ = Counting.__qualname__ = f"Counting{base.__name__}"
    return Counting


def safe_load(
    text: str | bytes,
    loader: type[BoundedLoader] = BoundedLoader,
    values: YamlValues | None = None,
) -> Any:
    """yaml.safe_load with the merge limit (TooMuchMerging past it), and NestedTooDeeply
    instead of RecursionError for a file nested too deeply to read. `values`: the count a
    counting() loader reads on (TooManyValues past its limit); None for any other loader."""
    # What yaml.load does, with a SafeLoader subclass.
    reader = loader(text) if values is None else loader(text, values)  # type: ignore[call-arg]
    try:
        return reader.get_single_data()
    except RecursionError:
        raise NestedTooDeeply("nested too deeply") from None
    finally:
        reader.dispose()

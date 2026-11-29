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

Only the standard library and yaml: the check's own process (app.run_worker) imports it.
"""

from typing import Any

import yaml

MAX_MERGED = 100_000  # mapping entries merge keys may copy while one document is read
REFUSED = "too many YAML merge keys"  # for reasons naming the file: "<file> ... : REFUSED"
_MERGE_TAG = "tag:yaml.org,2002:merge"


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

    def _check_merges(self, node: yaml.MappingNode) -> None:
        """PyYAML's own error for a merge value that isn't a mapping (or a list of them), for
        the first one its flatten_mapping would meet: each merge key once, in order, nested
        ones first, as it deletes each before going into it. Nothing is counted or copied."""
        state = self._checked.get(id(node))
        if state is None:
            state = [[value for key, value in node.value if key.tag == _MERGE_TAG], 0]
            self._checked[id(node)] = state
        values = state[0]
        while state[1] < len(values):
            value = values[state[1]]
            state[1] += 1
            if isinstance(value, yaml.MappingNode):
                self._check_merges(value)
            elif isinstance(value, yaml.SequenceNode):
                for sub in value.value:
                    if not isinstance(sub, yaml.MappingNode):
                        raise yaml.constructor.ConstructorError(
                            "while constructing a mapping",
                            node.start_mark,
                            f"expected a mapping for merging, but found {sub.id}",
                            sub.start_mark,
                        )
                    self._check_merges(sub)
            else:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"expected a mapping or list of mappings for merging, but found {value.id}",
                    value.start_mark,
                )

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        # Nodes live as long as their document is read, so their ids stay theirs till then.
        if id(node) in self._flat:
            return
        if id(node) in self._active:
            raise TooMuchMerging("a YAML mapping merges itself")
        self._check_merges(node)  # every merge value below is a mapping or a list of them
        self._active.add(id(node))
        try:
            for key_node, value_node in node.value:
                if key_node.tag != _MERGE_TAG:
                    continue
                merged = (
                    value_node.value if isinstance(value_node, yaml.SequenceNode) else [value_node]
                )
                for sub in merged:
                    self.flatten_mapping(sub)  # in place: merging it again copies no more
                    # An empty mapping counts too: every merge key costs the reader some work.
                    self.merged += max(len(sub.value), 1)
                    if self.merged > self.max_merged:
                        raise TooMuchMerging("too many merged YAML entries")
            super().flatten_mapping(node)  # counted before anything is copied
        finally:
            self._active.discard(id(node))
        self._flat.add(id(node))


def safe_load(text: str | bytes, loader: type[BoundedLoader] = BoundedLoader) -> Any:
    """yaml.safe_load with the merge limit (TooMuchMerging past it), and NestedTooDeeply
    instead of RecursionError for a file nested too deeply to read."""
    try:
        return yaml.load(text, Loader=loader)  # noqa: S506 - a SafeLoader subclass
    except RecursionError:
        raise NestedTooDeeply("nested too deeply") from None

"""YAML from untrusted places (playbooks, a repository's vars files, Galaxy requirements,
inventory source settings, lint settings) read with a limit on what merge keys copy.

A merge key (`<<: *base`, or `<<: [*a, *b]`) copies the merged mappings' entries into the
mapping while the document is read, so a small file whose mappings merge mappings that merge
others makes the reader copy millions of entries, holding the GIL all the while. Aliases alone
share what they point at and copy nothing. This loader counts the entries each merge would copy
before copying them and refuses the file past a limit; a mapping that merges itself (directly
or through other mappings), which would otherwise recurse until Python gives up, is refused the
same way. Both refusals are a yaml.YAMLError with a fixed message that never quotes the file.

Only the standard library and yaml: the check's own process (app.run_worker) imports it.
"""

from typing import Any

import yaml

MAX_MERGED = 100_000  # mapping entries merge keys may copy while one file is read
REFUSED = "too many YAML merge keys"  # for reasons naming the file: "<file> ... : REFUSED"
_MERGE_TAG = "tag:yaml.org,2002:merge"


class TooMuchMerging(yaml.YAMLError):
    """The file's merge keys would copy too many entries, or a mapping merges itself."""


class BoundedLoader(yaml.SafeLoader):
    """SafeLoader with the merge limit (`max_merged` entries per file)."""

    max_merged = MAX_MERGED

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self.merged = 0
        self._active: set[int] = set()  # mappings being flattened (a merge back into one loops)
        self._flat: set[int] = set()  # mappings already flattened (no merge keys left)

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        # Nodes live as long as the loader, so their ids stay theirs.
        if id(node) in self._flat:
            return
        if id(node) in self._active:
            raise TooMuchMerging("a YAML mapping merges itself")
        self._active.add(id(node))
        try:
            for key_node, value_node in node.value:
                if key_node.tag != _MERGE_TAG:
                    continue
                merged = (
                    value_node.value if isinstance(value_node, yaml.SequenceNode) else [value_node]
                )
                for sub in merged:
                    if not isinstance(sub, yaml.MappingNode):
                        continue  # SafeLoader refuses it below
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
    """yaml.safe_load with the merge limit (TooMuchMerging past it)."""
    return yaml.load(text, Loader=loader)  # noqa: S506 - a SafeLoader subclass

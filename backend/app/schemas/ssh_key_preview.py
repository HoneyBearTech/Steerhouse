from typing import Any, Literal

from pydantic import BaseModel, Field


class SshKeyPreviewIn(BaseModel):
    playbook_id: int
    # As typed on the run form, masked values ([REDACTED], [HIDDEN]) included: they are
    # reported as hidden, never looked up.
    extra_vars: dict[str, Any] = Field(default_factory=dict)


class SshKeyOut(BaseModel):
    type: str
    fingerprint: str | None  # SHA256:..., None for lines that aren't supported
    comment: str | None
    supported: bool
    note: str | None = None  # why it isn't supported


class SshKeySourceOut(BaseModel):
    """A task (or one item of its loop), or an extra var naming a key URL."""

    origin: Literal["task", "extra_vars"]
    play: str | None
    task: str | None
    variable: str | None  # the extra var, for origin "extra_vars"
    item: int | None  # 1-based loop item
    removes: bool  # state: absent
    url: str | None
    # ok: keys read; depends: can't be known before the run; hidden: a masked value (retype
    # it); refused: not fetched (not a public https URL, too long, or a list or mapping filled
    # in where text is expected); failed: fetching failed.
    status: Literal["ok", "depends", "hidden", "refused", "failed"]
    reason: str | None
    keys: list[SshKeyOut]
    other_lines: int  # lines that aren't keys (never shown)
    truncated: bool  # the list was cut off
    # Unknown variables a `default` (or `is defined`) stood in for: the inventory may set them.
    defaults: list[str]


class SshKeyPreviewOut(BaseModel):
    playbook_id: int
    commit: str | None  # a synced playbook's commit
    sources: list[SshKeySourceOut]
    notes: list[str]  # about the whole playbook (roles and included files aren't read, ...)

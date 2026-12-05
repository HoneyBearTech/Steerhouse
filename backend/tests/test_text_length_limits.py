"""Request forms and length-limited columns stay in step: a request field stored in a String(N)
column is checked to at most N characters before anything is written (a 422 naming the field,
never a database error and a 500). Every String(N) column is listed here: stored from a request
field (with that field's limit), checked another way, one of a fixed set of short values, or set
only by the server. A new column or field without a decision fails this test."""

import types
import typing

import annotated_types
import pytest
from email_validator.rfc_constants import EMAIL_MAX_LENGTH
from pydantic import BaseModel
from sqlalchemy import String
from webauthn.helpers import bytes_to_base64url

import app.models  # noqa: F401  (registers the tables)
from app.db import Base
from app.host_keys import MAX_NAME as HOST_KEY_MAX_NAME
from app.inventory_render import MAX_NAME as INVENTORY_MAX_NAME
from app.inventory_sources import MAX_PLUGIN_NAME, TRIGGERS
from app.passkeys import MAX_CREDENTIAL_ID_BYTES
from app.permissions import Role
from app.schemas.api_keys import ApiKeyCreate
from app.schemas.auth import PasskeyRegisterRequest, PasskeyRenameRequest
from app.schemas.credentials import CredentialCreate, MoveToStore, ReferenceUpdate
from app.schemas.git_sources import GitSourceCreate, GitSourceUpdate
from app.schemas.host_keys import ModeIn, TrustKey
from app.schemas.inventories import InventoryCreate, InventoryUpdate
from app.schemas.inventory_sources import SourceCreate, SourceUpdate
from app.schemas.notifications import ChannelCreate, ChannelUpdate
from app.schemas.playbooks import PlaybookCreate, PlaybookUpdate
from app.schemas.projects import ProjectCreate, ProjectUpdate
from app.schemas.run_templates import RunTemplateIn, RunTemplateLaunch
from app.schemas.runs import RunCreate
from app.schemas.users import UserCreate
from app.schemas.vault_passwords import VaultPasswordCreate

# Column -> the request fields stored in it. Their limit may be lower than the column's on
# purpose (UserCreate.username: 64 of 150).
REQUEST_FIELDS: dict[str, list[tuple[type[BaseModel], str]]] = {
    "users.username": [(UserCreate, "username")],
    "webauthn_credentials.name": [(PasskeyRegisterRequest, "name"), (PasskeyRenameRequest, "name")],
    "projects.name": [(ProjectCreate, "name"), (ProjectUpdate, "name")],
    "projects.description": [(ProjectCreate, "description"), (ProjectUpdate, "description")],
    "api_keys.name": [(ApiKeyCreate, "name")],
    "credentials.name": [(CredentialCreate, "name")],
    "credentials.description": [(CredentialCreate, "description")],
    "credentials.store_path": [
        (CredentialCreate, "store_path"),
        (ReferenceUpdate, "store_path"),
        (MoveToStore, "store_path"),
    ],
    "credentials.store_key": [
        (CredentialCreate, "store_key"),
        (ReferenceUpdate, "store_key"),
        (MoveToStore, "store_key"),
    ],
    "credentials.ssh_mount": [(CredentialCreate, "ssh_mount")],
    "credentials.ssh_role": [(CredentialCreate, "ssh_role")],
    "vault_passwords.name": [(VaultPasswordCreate, "name")],
    "vault_passwords.description": [(VaultPasswordCreate, "description")],
    "vault_passwords.store_path": [
        (VaultPasswordCreate, "store_path"),
        (ReferenceUpdate, "store_path"),
        (MoveToStore, "store_path"),
    ],
    "vault_passwords.store_key": [
        (VaultPasswordCreate, "store_key"),
        (ReferenceUpdate, "store_key"),
        (MoveToStore, "store_key"),
    ],
    "playbooks.name": [(PlaybookCreate, "name"), (PlaybookUpdate, "name")],
    **{
        f"git_sources.{field}": [(GitSourceCreate, field), (GitSourceUpdate, field)]
        for field in (
            "name",
            "url",
            "branch",
            "subdir",
            "web_url",
            "https_username",
            "token_store_path",
            "token_store_key",
        )
    },
    "inventories.name": [(InventoryCreate, "name"), (InventoryUpdate, "name")],
    "inventories.description": [(InventoryCreate, "description"), (InventoryUpdate, "description")],
    # Also written from scans and pasted known_hosts lines: app.host_keys.MAX_NAME (below).
    "inventory_host_keys.name": [(TrustKey, "name")],
    "inventory_host_keys.key_type": [(TrustKey, "key_type")],
    "inventory_sources.name": [(SourceCreate, "name"), (SourceUpdate, "name")],
    "inventory_sources.path": [(SourceCreate, "path"), (SourceUpdate, "path")],
    "runs.group_name": [(RunCreate, "group_name")],
    "runs.limit": [(RunCreate, "limit")],
    "run_templates.name": [(RunTemplateIn, "name")],
    "run_templates.description": [(RunTemplateIn, "description")],
    "run_templates.group_name": [(RunTemplateIn, "group_name")],
    "run_templates.limit": [(RunTemplateIn, "limit"), (RunTemplateLaunch, "limit")],
    "notification_channels.name": [(ChannelCreate, "name"), (ChannelUpdate, "name")],
}

# Column -> (how it is checked, the longest value that check lets through).
OTHER_CHECKS: dict[str, tuple[str, int]] = {
    "inventory_groups.name": ("app.inventory_render.MAX_NAME", INVENTORY_MAX_NAME),
    "inventory_hosts.hostname": ("app.inventory_render.MAX_NAME", INVENTORY_MAX_NAME),
    "inventory_host_keys.name": ("app.host_keys.MAX_NAME", HOST_KEY_MAX_NAME),
    "users.email": ("EmailStr (the email checker's maximum)", EMAIL_MAX_LENGTH),
    "inventory_sources.plugin": ("app.inventory_sources.MAX_PLUGIN_NAME", MAX_PLUGIN_NAME),
    "webauthn_credentials.credential_id": (
        "app.passkeys.MAX_CREDENTIAL_ID_BYTES, stored as base64url",
        len(bytes_to_base64url(b"\0" * MAX_CREDENTIAL_ID_BYTES)),
    ),
}


def _literal(model: type[BaseModel], field: str) -> list[str]:
    annotation = model.model_fields[field].annotation
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        (annotation,) = (a for a in typing.get_args(annotation) if a is not type(None))
    assert typing.get_origin(annotation) is typing.Literal, f"{model.__name__}.{field}"
    return list(typing.get_args(annotation))


# Column -> every value a request can put in it (a Literal or an enum).
FIXED_VALUES: dict[str, list[str]] = {
    "users.role": [role.value for role in Role],
    "project_members.role": [role.value for role in Role],
    "api_keys.preset": _literal(ApiKeyCreate, "preset"),
    "credentials.kind": _literal(CredentialCreate, "kind"),
    "git_sources.auth_kind": _literal(GitSourceCreate, "auth_kind")
    + _literal(GitSourceUpdate, "auth_kind"),
    "inventories.host_key_checking": _literal(ModeIn, "mode"),
    "inventory_sources.kind": _literal(SourceCreate, "kind"),
    "notification_channels.kind": _literal(ChannelCreate, "kind"),
    "inventory_refreshes.trigger": list(TRIGGERS),  # the server's own, but a fixed set
}

_WORKER = "sent by a worker, checked in app.internal_api"
_HASH = "a hash the server computes"
_ACTOR = "the signed-in user's name"
_STATUS = "a status the server sets"
_COMMIT = "a git commit id (40 or 64 hex characters)"
_ERROR = "an error message the server writes (clipped)"
_COPIED = "copied from a row it was checked for"

# Column -> why no request field reaches it.
SERVER_ONLY: dict[str, str] = {
    "users.password_hash": "a password hash",
    "users.created_by": _ACTOR,
    "users.sso_issuer": "the sign-in provider's configured issuer",
    "users.sso_subject": "the provider's subject (a separate roadmap item)",
    "users.webauthn_user_handle": "random, made by the server",
    "webauthn_credentials.aaguid": "a UUID the passkey library formats",
    "project_members.granted_by": "the sign-in provider mapping it: github or oidc",
    "api_keys.prefix": "random, made by the server",
    "api_keys.token_hash": _HASH,
    "api_keys.created_by": _ACTOR,
    "api_keys.last_used_ip": "the client's address",
    "api_keys.revoked_by": _ACTOR,
    "playbooks.repo_path": "a synced file's path, set by git sync",
    "git_sources.last_sync_status": _STATUS,
    "git_sources.last_sync_error": _ERROR,
    "git_sources.created_by": _ACTOR,
    "git_snapshots.commit": _COMMIT,
    "git_snapshots.commit_subject": "clipped by git sync",
    "git_snapshots.commit_author": "clipped by git sync",
    "git_snapshots.sha256": _HASH,
    "inventory_host_keys.fingerprint": "computed from the key",
    "inventory_host_keys.source": "scan, paste or learned",
    "inventory_host_keys.created_by": _ACTOR,
    "inventory_host_keys.confirmed_by": _ACTOR,
    "host_key_scans.requested_by": _ACTOR,
    "host_key_scans.status": _STATUS,
    "host_key_scans.worker_id": _WORKER,
    "host_key_scans.claim_token_hash": _HASH,
    "host_key_scans.job_token_hash": _HASH,
    "host_key_scans.error": _WORKER,
    "inventory_sources.last_error": _ERROR,
    "inventory_sources.created_by": _ACTOR,
    "inventory_source_outputs.sha256": _HASH,
    "inventory_source_outputs.input_sha256": _HASH,
    "inventory_source_outputs.git_commit": _COMMIT,
    "inventory_refresh_sources.name": _COPIED,
    "inventory_refresh_sources.plugin": _COPIED,
    "inventory_refresh_sources.status": _STATUS,
    "inventory_refresh_sources.error": _WORKER,
    "inventory_refresh_sources.input_sha256": _WORKER,
    "inventory_refresh_sources.git_commit": _COMMIT,
    "inventory_refreshes.status": _STATUS,
    "inventory_refreshes.requested_by": _ACTOR,
    "inventory_refreshes.worker_id": _WORKER,
    "inventory_refreshes.claim_token_hash": _HASH,
    "inventory_refreshes.job_token_hash": _HASH,
    "inventory_refreshes.error": _WORKER,
    "inventory_refreshes.stage": _STATUS,
    "inventory_snapshots.sha256": _HASH,
    "runs.playbook_name": _COPIED,
    "runs.inventory_name": _COPIED,
    "runs.credential_name": _COPIED,
    "runs.vault_password_name": _COPIED,
    "runs.status": _STATUS,
    "runs.triggered_by": _ACTOR,
    "runs.worker_id": _WORKER,
    "runs.inventory_sha256": _HASH,
    "runs.playbook_sha256": _HASH,
    "runs.host_key_checking": _COPIED,
    "runs.status_reason": "clipped by the server, or sent by a worker (app.internal_api)",
    "runs.claim_token_hash": _HASH,
    "runs.job_token_hash": _HASH,
    "runs.cancel_requested_by": _ACTOR,
    "runs.git_source_name": _COPIED,
    "runs.git_commit": _COMMIT,
    "runs.playbook_path": _COPIED,
    "runs.artifacts_sha256": _WORKER,
    "runs.artifacts_error": _WORKER,
    "run_cancel_requests.requested_by": _ACTOR,
    "run_templates.created_by": _ACTOR,
    "run_templates.updated_by": _ACTOR,
    "lint_jobs.requested_by": _ACTOR,
    "lint_jobs.target": "the content marker or a synced playbook's path",
    "lint_jobs.content_sha256": _HASH,
    "lint_jobs.git_commit": _COMMIT,
    "lint_jobs.status": _STATUS,
    "lint_jobs.worker_id": _WORKER,
    "lint_jobs.claim_token_hash": _HASH,
    "lint_jobs.job_token_hash": _HASH,
    "lint_jobs.error": _WORKER,
    "lint_jobs.ansible_lint_version": _WORKER,
    "workers.id": _WORKER,
    "galaxy_installs.status": _STATUS,
    "galaxy_installs.triggered_by": _ACTOR,
    "galaxy_installs.status_reason": "a reason the server writes",
    "audit_events.actor_username": "clipped by app.audit",
    "audit_events.action": "an action name in the code",
    "audit_events.target_type": "a target type in the code",
    "audit_events.target_name": "clipped by app.audit",
    "audit_events.outcome": "success or failure",
    "audit_events.ip": "clipped by app.audit",
    "notification_channels.created_by": _ACTOR,
    "notification_deliveries.event": "an event name in the code",
    "notification_deliveries.dedup_key": "made by the server",
    "notification_deliveries.status": _STATUS,
    "notification_deliveries.last_error": _ERROR,
    "secret_store_outage.kind": "app.secret_store OUTAGE_KINDS",
    "notification_alerts.key": "made by the server (a long worker id: a separate roadmap item)",
}


def _string_columns() -> dict[str, int]:
    return {
        f"{table.name}.{column.name}": column.type.length
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if isinstance(column.type, String) and column.type.length
    }


COLUMNS = _string_columns()


def _max_length(model: type[BaseModel], field: str) -> int | None:
    lengths = [
        m.max_length
        for m in model.model_fields[field].metadata
        if isinstance(m, annotated_types.MaxLen)
    ]
    return min(lengths) if lengths else None


@pytest.mark.parametrize("column", sorted(REQUEST_FIELDS))
def test_request_fields_are_no_longer_than_their_column(column: str) -> None:
    for model, field in REQUEST_FIELDS[column]:
        limit = _max_length(model, field)
        assert limit is not None, f"{model.__name__}.{field} has no max_length ({column})"
        assert limit <= COLUMNS[column], (
            f"{model.__name__}.{field} allows {limit} characters, {column} holds {COLUMNS[column]}"
        )


@pytest.mark.parametrize("column", sorted(OTHER_CHECKS))
def test_fields_checked_another_way_fit_their_column(column: str) -> None:
    check, longest = OTHER_CHECKS[column]
    assert longest <= COLUMNS[column], f"{check} allows {longest}, {column} holds {COLUMNS[column]}"


@pytest.mark.parametrize("column", sorted(FIXED_VALUES))
def test_every_fixed_value_fits_its_column(column: str) -> None:
    values = FIXED_VALUES[column]
    assert values
    assert max(map(len, values)) <= COLUMNS[column], column


def test_every_length_limited_column_has_a_decision() -> None:
    lists = (REQUEST_FIELDS, OTHER_CHECKS, FIXED_VALUES, SERVER_ONLY)
    decided = set().union(*lists)
    missing = sorted(set(COLUMNS) - decided)
    assert not missing, f"length-limited columns with no request check or reason: {missing}"
    stale = sorted(decided - set(COLUMNS))
    assert not stale, f"listed here but not a length-limited column: {stale}"
    server_and_request = sorted(set(SERVER_ONLY) & set().union(*lists[:3]))
    assert not server_and_request, (
        f"both set only by the server and from a request: {server_and_request}"
    )

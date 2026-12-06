"""Request forms and length-limited columns stay in step: a request field stored in a String(N)
column is checked to at most N characters before anything is written (a 422 naming the field,
never a database error and a 500). Every String(N) column is listed here: stored from a request
field (with that field's limit), checked another way, one of a fixed set of short values, or set
only by the server. From the other side, every text field of every request body (of the public
and the workers' API) is listed too: stored in one of those columns, or not stored in a
length-limited column at all. A new column or field without a decision fails this test."""

import enum
import types
import typing

import annotated_types
import pytest
from email_validator.rfc_constants import EMAIL_MAX_LENGTH
from fastapi import APIRouter, Body
from pydantic import BaseModel, EmailStr
from sqlalchemy import String
from webauthn.helpers import bytes_to_base64url

import app.models  # noqa: F401  (registers the tables)
from app.db import Base
from app.host_keys import MAX_NAME as HOST_KEY_MAX_NAME
from app.internal_api import (
    ArtifactsIn,
    ClaimIn,
    CompleteIn,
    HeartbeatIn,
    KeyscanCompleteIn,
    LintCompleteIn,
    RefreshCompleteIn,
    RefreshSourceResultIn,
    internal_app,
)
from app.internal_api import router as internal_router
from app.inventory_render import MAX_NAME as INVENTORY_MAX_NAME
from app.inventory_sources import MAX_PLUGIN_NAME, TRIGGERS
from app.main import app as public_app
from app.models import RunStatus
from app.passkeys import MAX_CREDENTIAL_ID_BYTES
from app.schemas.api_keys import ApiKeyCreate
from app.schemas.auth import PasskeyRegisterRequest, PasskeyRenameRequest
from app.schemas.credentials import CredentialCreate, MoveToStore, ReferenceUpdate
from app.schemas.git_sources import GitSourceCreate, GitSourceUpdate
from app.schemas.host_keys import ModeIn, PasteIn, TrustKey
from app.schemas.inventories import (
    GroupCreate,
    GroupUpdate,
    HostCreate,
    HostUpdate,
    InventoryCreate,
    InventoryUpdate,
)
from app.schemas.inventory_sources import SourceCreate, SourceUpdate
from app.schemas.notifications import ChannelCreate, ChannelUpdate
from app.schemas.playbooks import PlaybookCreate, PlaybookUpdate
from app.schemas.projects import MemberAdd, MemberUpsert, ProjectCreate, ProjectUpdate
from app.schemas.run_templates import RunTemplateIn, RunTemplateLaunch
from app.schemas.runs import RunCreate
from app.schemas.users import UserCreate, UserUpdate
from app.schemas.vault_passwords import VaultPasswordCreate
from tests.routes import iter_api_routes

_WORKER_IDS = [(ClaimIn, "worker_id"), (HeartbeatIn, "worker_id")]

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
    # A template launch's limit is for that run only: the template keeps its own.
    "runs.limit": [(RunCreate, "limit"), (RunTemplateLaunch, "limit")],
    "run_templates.name": [(RunTemplateIn, "name")],
    "run_templates.description": [(RunTemplateIn, "description")],
    "run_templates.group_name": [(RunTemplateIn, "group_name")],
    "run_templates.limit": [(RunTemplateIn, "limit")],
    "notification_channels.name": [(ChannelCreate, "name"), (ChannelUpdate, "name")],
    # Sent by workers (app.internal_api).
    "workers.id": _WORKER_IDS,
    "runs.worker_id": _WORKER_IDS,
    "host_key_scans.worker_id": _WORKER_IDS,
    "inventory_refreshes.worker_id": _WORKER_IDS,
    "lint_jobs.worker_id": _WORKER_IDS,
    "runs.status_reason": [(CompleteIn, "reason")],  # the server's own reasons are clipped
    "runs.artifacts_sha256": [(ArtifactsIn, "sha256")],  # kept once it matches the upload
    "runs.artifacts_error": [(ArtifactsIn, "error")],
    "host_key_scans.error": [(KeyscanCompleteIn, "error")],
    "inventory_refreshes.error": [(RefreshCompleteIn, "error")],
    "inventory_refresh_sources.error": [(RefreshSourceResultIn, "error")],
    # Also the source's own last error (app.inventory_sources.record_source_failure, which clips
    # to 1,000 too); the server's own errors are clipped.
    "inventory_sources.last_error": [(RefreshSourceResultIn, "error")],
    "lint_jobs.error": [(LintCompleteIn, "error")],
    "lint_jobs.ansible_lint_version": [(LintCompleteIn, "version")],
}

# Column -> (how it is checked, the longest value that check lets through, the request fields
# it is read from).
OTHER_CHECKS: dict[str, tuple[str, int, list[tuple[type[BaseModel], str]]]] = {
    "inventory_groups.name": (
        "app.inventory_render.MAX_NAME",
        INVENTORY_MAX_NAME,
        [(GroupCreate, "name"), (GroupUpdate, "name")],
    ),
    "inventory_hosts.hostname": (
        "app.inventory_render.MAX_NAME",
        INVENTORY_MAX_NAME,
        [(HostCreate, "hostname"), (HostUpdate, "hostname")],
    ),
    "inventory_host_keys.name": (
        "app.host_keys.MAX_NAME (each known_hosts line's names)",
        HOST_KEY_MAX_NAME,
        [(PasteIn, "known_hosts"), (CompleteIn, "learned_host_keys")],
    ),
    "users.email": (
        "EmailStr (the email checker's maximum)",
        EMAIL_MAX_LENGTH,
        [(UserCreate, "email"), (UserUpdate, "email")],
    ),
    "inventory_sources.plugin": (
        "app.inventory_sources.MAX_PLUGIN_NAME (read from the config)",
        MAX_PLUGIN_NAME,
        [(SourceCreate, "config"), (SourceUpdate, "config")],
    ),
    "webauthn_credentials.credential_id": (
        "app.passkeys.MAX_CREDENTIAL_ID_BYTES, stored as base64url",
        len(bytes_to_base64url(b"\0" * MAX_CREDENTIAL_ID_BYTES)),
        [],  # from the passkey library's reading of a JSON object, not a text field
    ),
}


def _choices(annotation) -> list[str] | None:
    """Every value a Literal or enum field (optional or not, or a list of them) accepts; None
    for a field that isn't one."""
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return [str(member.value) for member in annotation]
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin is typing.Literal:
        return [str(arg) for arg in args]
    if origin is typing.Annotated:
        return _choices(args[0])
    if origin in (typing.Union, types.UnionType, list, tuple):
        found = [_choices(a) for a in args if a is not type(None)]
        if any(values is not None for values in found):
            return [value for values in found if values is not None for value in values]
    return None


# Column -> the Literal or enum request fields stored in it: every value they accept must fit.
FIXED_VALUES: dict[str, list[tuple[type[BaseModel], str]]] = {
    "users.role": [(UserCreate, "role"), (UserUpdate, "role")],
    "project_members.role": [(MemberAdd, "role"), (MemberUpsert, "role")],
    "api_keys.preset": [(ApiKeyCreate, "preset")],
    "credentials.kind": [(CredentialCreate, "kind")],
    "git_sources.auth_kind": [(GitSourceCreate, "auth_kind"), (GitSourceUpdate, "auth_kind")],
    "inventories.host_key_checking": [(ModeIn, "mode")],
    "inventory_sources.kind": [(SourceCreate, "kind")],
    "notification_channels.kind": [(ChannelCreate, "kind")],
    # A worker's report of how a job ended (app.internal_api).
    "runs.status": [(CompleteIn, "status")],
    "lint_jobs.status": [(LintCompleteIn, "status")],
    "inventory_refreshes.status": [(RefreshCompleteIn, "status")],
    "host_key_scans.status": [(KeyscanCompleteIn, "status")],
}

_RUN_STATUSES = [status.value for status in RunStatus]

# Column -> the fixed set of values the server itself writes there (checked with the above).
SERVER_VALUES: dict[str, list[str]] = {
    "inventory_refreshes.trigger": list(TRIGGERS),
    "runs.status": _RUN_STATUSES,
    "lint_jobs.status": _RUN_STATUSES,
    "inventory_refreshes.status": _RUN_STATUSES,
    "host_key_scans.status": _RUN_STATUSES,
}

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
    "host_key_scans.claim_token_hash": _HASH,
    "host_key_scans.job_token_hash": _HASH,
    "inventory_sources.created_by": _ACTOR,
    "inventory_source_outputs.sha256": _HASH,
    "inventory_source_outputs.input_sha256": _HASH,
    "inventory_source_outputs.git_commit": _COMMIT,
    "inventory_refresh_sources.name": _COPIED,
    "inventory_refresh_sources.plugin": _COPIED,
    "inventory_refresh_sources.status": _STATUS,
    "inventory_refresh_sources.input_sha256": _HASH,
    "inventory_refresh_sources.git_commit": _COMMIT,
    "inventory_refreshes.requested_by": _ACTOR,
    "inventory_refreshes.claim_token_hash": _HASH,
    "inventory_refreshes.job_token_hash": _HASH,
    "inventory_refreshes.stage": _STATUS,
    "inventory_snapshots.sha256": _HASH,
    "runs.playbook_name": _COPIED,
    "runs.inventory_name": _COPIED,
    "runs.credential_name": _COPIED,
    "runs.vault_password_name": _COPIED,
    "runs.triggered_by": _ACTOR,
    "runs.inventory_sha256": _HASH,
    "runs.playbook_sha256": _HASH,
    "runs.host_key_checking": _COPIED,
    "runs.claim_token_hash": _HASH,
    "runs.job_token_hash": _HASH,
    "runs.cancel_requested_by": _ACTOR,
    "runs.git_source_name": _COPIED,
    "runs.git_commit": _COMMIT,
    "runs.playbook_path": _COPIED,
    "run_cancel_requests.requested_by": _ACTOR,
    "run_templates.created_by": _ACTOR,
    "run_templates.updated_by": _ACTOR,
    "lint_jobs.requested_by": _ACTOR,
    "lint_jobs.target": "the content marker or a synced playbook's path",
    "lint_jobs.content_sha256": _HASH,
    "lint_jobs.git_commit": _COMMIT,
    "lint_jobs.claim_token_hash": _HASH,
    "lint_jobs.job_token_hash": _HASH,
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


_SECRET = "a secret: encrypted or hashed, never in a length-limited column"
_CHECKED = "only compared with what is stored (a password, a code, a token's hash)"
_JSON = "kept in a JSON column"
_FILE = "content, kept in a file or a Text column"

# "Model.field" -> why this request text field never reaches a length-limited column.
NOT_STORED: dict[str, str] = {
    "ApiKeyCreate.allowed_networks": _JSON,
    "ApiKeyCreate.current_password": _CHECKED,
    "ApiKeyLimits.allowed_networks": _JSON,
    "ApiKeyRotate.current_password": _CHECKED,
    "ChangePasswordRequest.current_password": _CHECKED,
    "ChangePasswordRequest.new_password": _SECRET,
    "LoginRequest.username": _CHECKED,
    "LoginRequest.password": _CHECKED,
    "MfaLoginRequest.code": _CHECKED,
    "MfaLoginRequest.recovery_code": _CHECKED,
    "PasswordConfirmRequest.current_password": _CHECKED,
    "RemovePasskeyRequest.code": _CHECKED,
    "RemovePasskeyRequest.current_password": _CHECKED,
    "TotpCodeRequest.code": _CHECKED,
    "TotpDisableRequest.code": _CHECKED,
    "TotpDisableRequest.current_password": _CHECKED,
    "CredentialCreate.private_key": _SECRET,
    "CredentialCreate.ssh_principals": _JSON,
    "EgressExtra.target": _JSON,
    "EgressExtra.ports": _JSON,
    "EgressExtra.note": _JSON,
    "RequirementsPayload.content": _FILE,
    "GitSourceCreate.playbook_globs": _JSON,
    "GitSourceCreate.token": _SECRET,
    "GitSourceUpdate.playbook_globs": _JSON,
    "GitSourceUpdate.token": _SECRET,
    "TrustHostKey.fingerprint": "picks a scanned key; the keys go in a Text column",
    "TrustHostKey.known_hosts": "kept in a Text column",
    "ScanIn.hosts": "the hosts to scan (the job's JSON)",
    "ScanIn.extra": "the hosts to scan (the job's JSON)",
    "LintContentIn.content": _FILE,
    "ChannelCreate.url": _SECRET,
    "ChannelCreate.secret": _SECRET,
    "ChannelCreate.token": _SECRET,
    "ChannelCreate.user_key": _SECRET,
    "ChannelCreate.recipients": _SECRET,
    "ChannelCreate.events": _JSON,
    "ChannelUpdate.url": _SECRET,
    "ChannelUpdate.secret": _SECRET,
    "ChannelUpdate.token": _SECRET,
    "ChannelUpdate.user_key": _SECRET,
    "ChannelUpdate.recipients": _SECRET,
    "ChannelUpdate.events": _JSON,
    "PlaybookCreate.content": _FILE,
    "PlaybookUpdate.content": _FILE,
    "MemberAdd.username": "looks a user up",
    "UserCreate.password": _SECRET,
    "UserUpdate.password": _SECRET,
    "VaultDecryptRequest.ciphertext": "decrypted and given back, never stored",
    "VaultEncryptRequest.plaintext": "encrypted and given back, never stored",
    "VaultEncryptRequest.var_name": "only shapes the answer",
    "VaultPasswordCreate.password": _SECRET,
    # Sent by workers (app.internal_api).
    "ArtifactFile.path": _JSON,
    "EgressAddressesIn.host": _JSON,
    "EgressAddressesIn.address": _JSON,
    "EgressAddressesIn.addresses": _JSON,
    "EgressExtraIn.target": _JSON,
    "EgressExtraIn.addresses": _JSON,
    "EgressRefusedIn.address": _JSON,
    "EgressReportIn.warnings": _JSON,
    "EgressUnresolvedIn.host": _JSON,
    "EgressUnresolvedIn.address": _JSON,
    "EgressUnresolvedIn.reason": _JSON,
    "FindingIn.rule": _JSON,
    "FindingIn.message": _JSON,
    "FindingIn.details": _JSON,
    "FindingIn.path": _JSON,
    "FindingIn.url": _JSON,
    "HeartbeatKeyscan.claim_token": _CHECKED,
    "HeartbeatLint.claim_token": _CHECKED,
    "HeartbeatRefresh.claim_token": _CHECKED,
    "HeartbeatRun.claim_token": _CHECKED,
    "HostKeyProblemIn.host": _JSON,
    "HostKeyProblemIn.name": _JSON,
    "HostKeyProblemIn.key_type": _JSON,
    "HostKeyProblemIn.presented": _JSON,
    "JobIn.job_token": _CHECKED,
    "KeyscanCompleteIn.lines": "parsed into the scan's results (JSON)",
    "RefreshCompleteIn.sha256": "compared with the upload's",
    "RefreshSourceResultIn.sha256": "compared with the upload's",
    # Literal fields.
    "ClaimIn.kinds": "the kinds of job a worker asks for",
    "EgressRefusedIn.protocol": _JSON,
    "FindingIn.level": _JSON,
    "HostKeyProblemIn.problem": _JSON,
    "RefreshSourceResultIn.status": "only compared: a failed source is written as failed",
}

# "METHOD /path name" -> why a text (or Literal) body parameter that isn't part of a request
# model never reaches a length-limited column. None today.
LOOSE_BODY_PARAMS: dict[str, str] = {}


def _is_text(annotation) -> bool:
    """str (EmailStr too), optional or not, or a list of them. Literals and enums: _choices();
    dicts (extra vars, env, a passkey's JSON) go in JSON or encrypted columns."""
    if annotation is str or annotation is EmailStr:
        return True
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin is typing.Annotated:
        return _is_text(args[0])
    if origin in (typing.Union, types.UnionType, list, tuple):
        return any(_is_text(a) for a in args if a is not type(None))
    return False


def _models_in(annotation, found: set[type[BaseModel]]) -> None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation not in found:
            found.add(annotation)
            for field in annotation.model_fields.values():
                _models_in(field.annotation, found)
        return
    for arg in typing.get_args(annotation):
        _models_in(arg, found)


def _is_decided(annotation) -> bool:
    """A text or Literal/enum value: one that needs a decision here."""
    return _is_text(annotation) or _choices(annotation) is not None


def _collect(routes) -> tuple[set[type[BaseModel]], set[str]]:
    """The pydantic models the routes read from request bodies (and the models nested in them),
    and their text or Literal body parameters outside any model ("METHOD /path name")."""
    models: set[type[BaseModel]] = set()
    loose: set[str] = set()
    for route in routes:
        dependants = [route.dependant]
        while dependants:
            dependant = dependants.pop()
            dependants += dependant.dependencies
            for param in dependant.body_params:
                annotation = param.field_info.annotation
                found: set[type[BaseModel]] = set()
                _models_in(annotation, found)
                models |= found
                if not found and _is_decided(annotation):
                    loose |= {f"{method} {route.path} {param.name}" for method in route.methods}
    return models, loose


def _api_routes() -> list:
    internal = [r for r in internal_router.routes if hasattr(r, "dependant")]
    served = sum(len(operations) for operations in internal_app.openapi()["paths"].values())
    assert sum(len(r.methods) for r in internal) == served, "missed workers' API routes"
    return [*iter_api_routes(public_app), *internal]


REQUEST_MODELS, LOOSE_PARAMS = _collect(_api_routes())


def _listed_fields() -> set[str]:
    fields = {f"{m.__name__}.{f}" for pairs in REQUEST_FIELDS.values() for m, f in pairs}
    fields |= {f"{m.__name__}.{f}" for _, _, pairs in OTHER_CHECKS.values() for m, f in pairs}
    fields |= {f"{m.__name__}.{f}" for pairs in FIXED_VALUES.values() for m, f in pairs}
    return fields


def _text_fields() -> set[str]:
    """Every text or Literal/enum field of the request models."""
    return {
        f"{model.__name__}.{name}"
        for model in REQUEST_MODELS
        for name, field in model.model_fields.items()
        if _is_decided(field.annotation)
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
    check, longest, _fields = OTHER_CHECKS[column]
    assert longest <= COLUMNS[column], f"{check} allows {longest}, {column} holds {COLUMNS[column]}"


@pytest.mark.parametrize("column", sorted(set(FIXED_VALUES) | set(SERVER_VALUES)))
def test_every_fixed_value_fits_its_column(column: str) -> None:
    values = list(SERVER_VALUES.get(column, []))
    for model, field in FIXED_VALUES.get(column, []):
        choices = _choices(model.model_fields[field].annotation)
        assert choices, f"{model.__name__}.{field} is not a Literal or an enum ({column})"
        values += choices
    too_long = [value for value in values if len(value) > COLUMNS[column]]
    assert not too_long, f"{column} holds {COLUMNS[column]} characters, not {too_long}"


def test_every_length_limited_column_has_a_decision() -> None:
    lists = (REQUEST_FIELDS, OTHER_CHECKS, FIXED_VALUES, SERVER_VALUES, SERVER_ONLY)
    decided = set().union(*lists)
    missing = sorted(set(COLUMNS) - decided)
    assert not missing, f"length-limited columns with no request check or reason: {missing}"
    stale = sorted(decided - set(COLUMNS))
    assert not stale, f"listed here but not a length-limited column: {stale}"
    server_and_request = sorted(set(SERVER_ONLY) & set().union(*lists[:4]))
    assert not server_and_request, (
        f"both set only by the server and from a request: {server_and_request}"
    )


def test_every_request_text_field_has_a_decision() -> None:
    assert len(REQUEST_MODELS) > 50, "request body enumeration returned suspiciously few models"
    names = [m.__name__ for m in REQUEST_MODELS]
    assert len(names) == len(set(names)), "two request models share a name: list them by module"
    text, listed = _text_fields(), _listed_fields()
    missing = sorted(text - listed - set(NOT_STORED))
    assert not missing, f"request text or Literal fields with no length check or reason: {missing}"
    stale = sorted(
        (listed | set(NOT_STORED))
        - {f"{model.__name__}.{name}" for model in REQUEST_MODELS for name in model.model_fields}
    )
    assert not stale, f"listed here but not a request body field: {stale}"
    stored_and_not = sorted(listed & set(NOT_STORED))
    assert not stored_and_not, f"both stored and not stored: {stored_and_not}"


def test_every_loose_text_body_parameter_has_a_decision() -> None:
    missing = sorted(LOOSE_PARAMS - set(LOOSE_BODY_PARAMS))
    assert not missing, f"text body parameters with no length check or reason: {missing}"
    stale = sorted(set(LOOSE_BODY_PARAMS) - LOOSE_PARAMS)
    assert not stale, f"listed here but not a body parameter: {stale}"


def test_loose_text_body_parameters_are_found() -> None:
    """The walk sees a text or Literal body parameter that isn't part of a request model."""
    router = APIRouter()

    @router.post("/things")
    def make_thing(
        name: typing.Annotated[str, Body(embed=True)],
        kind: typing.Annotated[typing.Literal["a", "b"], Body(embed=True)],
        extra: typing.Annotated[dict, Body(embed=True)],
        payload: TrustKey,
    ) -> None: ...

    models, loose = _collect(router.routes)
    assert loose == {"POST /things name", "POST /things kind"}
    assert models == {TrustKey}

import hashlib
import logging

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit
from app.db import get_db
from app.git_sync import MAX_PLAYBOOK_BYTES
from app.hardening import client_ip
from app.lint import CONTENT_TARGET, enqueue_lint
from app.models import GitSnapshot, GitSource, LintJob, Playbook, User
from app.notify import notifier
from app.permissions import Permission, Scope, guard
from app.queue import QUEUE_TOPIC
from app.routers.lint import lint_out
from app.routers.runs import pin_snapshot
from app.schemas.lint import LintContentIn, LintJobOut
from app.schemas.playbooks import PlaybookCreate, PlaybookDetail, PlaybookSummary, PlaybookUpdate
from app.scoping import get_scoped, readable_project_ids, resolve_write_project
from app.scrub import UNREADABLE, _SecretsLoader
from app.storage import playbook_path
from app.yaml_limits import TooManyValues, YamlValues, safe_load

logger = logging.getLogger(__name__)

_guard = guard(Permission.CONTENT_READ, Permission.CONTENT_WRITE, scope=Scope.PROJECT)
router = APIRouter(dependencies=[Depends(_guard)])


def _too_large(content: str, to: str) -> None:
    """413 for a playbook over MAX_PLAYBOOK_BYTES of UTF-8, the limit of runs, checks and git
    sync: checked before it is read. A lone surrogate (JSON allows `"\\ud800"`), which can't be
    turned into UTF-8, is counted as three bytes here and refused as broken YAML when read."""
    if len(content.encode("utf-8", "surrogatepass")) > MAX_PLAYBOOK_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"The playbook is too large to {to} (over {MAX_PLAYBOOK_BYTES // 1024} KiB)",
        )


def _validate_yaml(content: str) -> None:
    """Refuses a playbook too large to save, or that isn't YAML a run's reader can read: read
    with the same YAML reader, byte limit and value limit as a run (app.scrub._SecretsLoader:
    libyaml with Ansible's tags), counting its values on a YamlValues of its own, so reading
    stops past MAX_YAML_VALUES. So most playbooks that save also read in a run, but not all:
    a run also reads the playbook as JSON (with a nesting limit), counts its vars files' values
    with the playbook's, and has a deadline."""
    _too_large(content, "save")
    values = YamlValues()  # this save's own
    try:
        safe_load(content, _SecretsLoader, values)
    except TooManyValues:  # first: never a file that isn't YAML, nor an unreadable one
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"The playbook has too many YAML values (more than {values.limit:,})",
        ) from None
    # Too many merges or nested too deeply too (yaml.YAMLError). UnicodeEncodeError: a lone
    # surrogate, which libyaml can't be given (a ValueError: before the next).
    except (yaml.YAMLError, UnicodeEncodeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid YAML: {exc}") from exc
    except (ValueError, OverflowError, KeyError, IndexError, AttributeError, TypeError):
        # A value that can't be turned into a date, number or other type (TypeError: a
        # `!!timestamp` tagged mapping): never the error, which may quote the file.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid YAML: {UNREADABLE}") from None


def _git_info(db: Session, playbooks: list[Playbook]) -> dict[int, tuple[str, str | None]]:
    """{source id: (name, current commit)} for the synced playbooks among `playbooks`."""
    ids = {p.source_id for p in playbooks if p.source_id is not None}
    if not ids:
        return {}
    rows = db.execute(
        select(GitSource.id, GitSource.name, GitSnapshot.commit)
        .outerjoin(GitSnapshot, GitSnapshot.id == GitSource.current_snapshot_id)
        .where(GitSource.id.in_(ids))
    ).all()
    return {source_id: (name, commit) for source_id, name, commit in rows}


def _summary(playbook: Playbook, git: dict[int, tuple[str, str | None]]) -> dict:
    name, commit = git.get(playbook.source_id, (None, None))
    return {
        "id": playbook.id,
        "name": playbook.name,
        "project_id": playbook.project_id,
        "created_at": playbook.created_at,
        "updated_at": playbook.updated_at,
        "source_id": playbook.source_id,
        "source_name": name,
        "repo_path": playbook.repo_path,
        "commit": commit,
        "missing_at": playbook.missing_at,
    }


def _to_detail(db: Session, playbook: Playbook, content: str) -> PlaybookDetail:
    return PlaybookDetail(**_summary(playbook, _git_info(db, [playbook])), content=content)


def _read_only(db: Session, playbook: Playbook) -> HTTPException:
    source = db.get(GitSource, playbook.source_id)
    return HTTPException(
        status.HTTP_409_CONFLICT,
        f"This playbook is synced from git source {source.name!r}: change it in the repository",
    )


@router.get("", response_model=list[PlaybookSummary])
def list_playbooks(
    request: Request,
    project_id: int | None = Query(None),
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> list[dict]:
    ids = readable_project_ids(db, user, request, Permission.CONTENT_READ, project_id)
    query = db.query(Playbook)
    if ids is not None:
        query = query.filter(Playbook.project_id.in_(ids))
    playbooks = query.order_by(Playbook.name).all()
    git = _git_info(db, playbooks)
    return [_summary(playbook, git) for playbook in playbooks]


def _content_detail(content: str) -> dict:
    """What the audit log keeps of a playbook's content: enough to tell versions apart."""
    data = content.encode()
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _ref(playbook: Playbook) -> dict:
    """Taken before a delete: the row's attributes are gone after its commit."""
    return {
        "target_id": playbook.id,
        "target_name": playbook.name,
        "project_id": playbook.project_id,
    }


def _audit(db: Session, action: str, user: User, request: Request, ref: dict, **detail) -> None:
    audit.record(
        db,
        action,
        actor=user,
        target_type="playbook",
        ip=client_ip(request),
        detail=detail or None,
        **ref,
    )


@router.post("", response_model=PlaybookDetail, status_code=status.HTTP_201_CREATED)
def create_playbook(
    payload: PlaybookCreate,
    request: Request,
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> PlaybookDetail:
    project_id = resolve_write_project(
        db, user, request, payload.project_id, Permission.CONTENT_WRITE
    )
    _validate_yaml(payload.content)
    playbook = Playbook(name=payload.name, project_id=project_id)
    db.add(playbook)
    db.commit()
    db.refresh(playbook)
    playbook_path(playbook.id).write_text(payload.content)
    _audit(db, "playbook.create", user, request, _ref(playbook), **_content_detail(payload.content))
    return _to_detail(db, playbook, payload.content)


@router.get("/{playbook_id}", response_model=PlaybookDetail)
def get_playbook(
    playbook_id: int,
    request: Request,
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> PlaybookDetail:
    playbook = get_scoped(
        db, user, request, Playbook, playbook_id, Permission.CONTENT_READ, "Playbook not found"
    )
    return _to_detail(db, playbook, playbook_path(playbook.id).read_text())


@router.put("/{playbook_id}", response_model=PlaybookDetail)
def update_playbook(
    playbook_id: int,
    payload: PlaybookUpdate,
    request: Request,
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> PlaybookDetail:
    playbook = get_scoped(
        db, user, request, Playbook, playbook_id, Permission.CONTENT_WRITE, "Playbook not found"
    )
    if playbook.source_id is not None:
        raise _read_only(db, playbook)
    detail: dict = {}
    if payload.content is not None:
        _validate_yaml(payload.content)
    if payload.name is not None and payload.name != playbook.name:
        detail["renamed_from"] = playbook.name
        playbook.name = payload.name
    # The database checks the new name before the file changes: a name it refuses leaves the
    # content as it was. The commit comes after the write.
    db.flush()
    if payload.content is not None:
        before = _content_detail(playbook_path(playbook.id).read_text())
        playbook_path(playbook.id).write_text(payload.content)
        after = _content_detail(payload.content)
        if after != before:
            detail |= {"sha256_before": before["sha256"], **after}
    db.commit()
    db.refresh(playbook)
    if detail:
        _audit(db, "playbook.update", user, request, _ref(playbook), **detail)
    return _to_detail(db, playbook, playbook_path(playbook.id).read_text())


@router.delete("/{playbook_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_playbook(
    playbook_id: int,
    request: Request,
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> None:
    playbook = get_scoped(
        db, user, request, Playbook, playbook_id, Permission.CONTENT_WRITE, "Playbook not found"
    )
    if playbook.source_id is not None and playbook.missing_at is None:
        raise _read_only(db, playbook)  # only once it is gone upstream
    path, ref = playbook_path(playbook.id), _ref(playbook)
    detail = _content_detail(path.read_text()) if path.exists() else {}
    db.delete(playbook)
    db.commit()
    path.unlink(missing_ok=True)
    _audit(db, "playbook.delete", user, request, ref, **detail)


# --- playbook checks (Phase 5B) -------------------------------------------------------------


def _queued(db: Session, lint: LintJob) -> LintJobOut:
    try:
        db.commit()
    except IntegrityError as exc:  # another check of yours was queued at the same moment
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Another check of yours is being queued: try again"
        ) from exc
    db.refresh(lint)
    logger.info("check %s queued by %s (%s)", lint.id, lint.requested_by, lint.target)
    notifier.notify(QUEUE_TOPIC)  # wake the workers waiting for a claim
    return lint_out(db, lint)


@router.post("/lint", response_model=LintJobOut, status_code=status.HTTP_202_ACCEPTED)
def lint_content(
    payload: LintContentIn,
    request: Request,
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> LintJobOut:
    """Checks text with ansible-lint (unsaved, even invalid YAML) in a worker, with the
    Galaxy collections and roles. Poll GET /api/lint-jobs/{id} for the findings."""
    project_id = resolve_write_project(
        db, user, request, payload.project_id, Permission.CONTENT_WRITE
    )
    _too_large(payload.content, "check")
    lint = enqueue_lint(db, user, project_id, target=CONTENT_TARGET, content=payload.content)
    return _queued(db, lint)


@router.post("/{playbook_id}/lint", response_model=LintJobOut, status_code=status.HTTP_202_ACCEPTED)
def lint_playbook(
    playbook_id: int,
    request: Request,
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> LintJobOut:
    """Checks a saved playbook; one synced from git inside its repository at the source's
    current commit, with the repository's own ansible-lint config, roles and collections."""
    playbook = get_scoped(
        db, user, request, Playbook, playbook_id, Permission.CONTENT_WRITE, "Playbook not found"
    )
    if playbook.source_id is not None:
        git = pin_snapshot(db, playbook)["columns"]
        lint = enqueue_lint(
            db,
            user,
            playbook.project_id,
            target=git["playbook_path"],
            playbook_id=playbook.id,
            snapshot_id=git["git_snapshot_id"],
            commit=git["git_commit"],
        )
    else:
        content = playbook_path(playbook.id).read_text(encoding="utf-8")
        _too_large(content, "check")
        lint = enqueue_lint(
            db, user, playbook.project_id, target=CONTENT_TARGET, content=content,
            playbook_id=playbook.id,
        )  # fmt: skip
    return _queued(db, lint)

"""POST /api/runs/ssh-keys: the SSH keys a run of a playbook would install, before it starts
(app.ssh_key_preview). It starts, changes and blocks nothing. Included before the runs router
so the path can't be taken for a run id."""

import json
import threading
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app import audit, ssh_key_preview
from app.db import get_db
from app.hardening import FailureThrottle, client_ip
from app.models import Playbook, User
from app.permissions import Permission, Scope, guard
from app.routers.runs import MAX_PLAYBOOK_SNAPSHOT_BYTES, pin_snapshot
from app.schemas.ssh_key_preview import SshKeyPreviewIn, SshKeyPreviewOut
from app.scoping import get_scoped
from app.storage import playbook_path

router = APIRouter()

# People only (no API keys), who may start runs; at most 10 previews a minute each.
_guard = guard(Permission.CONTENT_READ, Permission.RUNS_TRIGGER, scope=Scope.PROJECT)
preview_throttle = FailureThrottle(max_failures=10, window_seconds=60)
MAX_EXTRA_VARS_BYTES = 64 * 1024
# Each preview holds a worker thread while it fetches (up to its 20 s): at most two at once on
# this server, whoever asks; the rest are told to try again straight away.
MAX_AT_ONCE = 2
preview_slots = threading.BoundedSemaphore(MAX_AT_ONCE)


def _playbook_text(db: Session, playbook: Playbook) -> tuple[str, str | None]:
    """The playbook as a run would read it now, and the commit for a synced one."""
    if playbook.source_id is not None:
        git = pin_snapshot(db, playbook, lock=False)
        raw = git["text"].encode()
        commit = git["columns"]["git_commit"]
    else:
        try:
            raw = playbook_path(playbook.id).read_bytes()
        except OSError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, "The playbook can't be read") from exc
        commit = None
    if len(raw) > MAX_PLAYBOOK_SNAPSHOT_BYTES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"The playbook is too large to run (over {MAX_PLAYBOOK_SNAPSHOT_BYTES // 1024} KiB)",
        )
    return raw.decode("utf-8", errors="replace"), commit


@router.post("/ssh-keys", response_model=SshKeyPreviewOut)
def preview_ssh_keys(
    payload: SshKeyPreviewIn,
    request: Request,
    user: User = Depends(_guard),
    db: Session = Depends(get_db),
) -> SshKeyPreviewOut:
    """The keys the playbook's authorized_key tasks would install or remove, filled in from
    these extra vars and the playbook's own vars, with key URLs fetched (public https
    addresses only). Tasks in roles and included files aren't read."""
    size = len(json.dumps(payload.extra_vars, separators=(",", ":"), default=str))
    if size > MAX_EXTRA_VARS_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"The extra vars are too large to preview (over {MAX_EXTRA_VARS_BYTES // 1024} KiB)",
        )
    if preview_throttle.blocked(user.id):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many previews; try again in a minute"
        )
    preview_throttle.record_failure(user.id)  # every preview counts
    playbook = get_scoped(
        db,
        user,
        request,
        Playbook,
        payload.playbook_id,
        Permission.RUNS_TRIGGER,
        "Playbook not found",
    )
    text, commit = _playbook_text(db, playbook)
    project_id, playbook_id, playbook_name = playbook.project_id, playbook.id, playbook.name
    # End the transaction before any URL is fetched: nothing stays open meanwhile.
    db.commit()

    if not preview_slots.acquire(blocking=False):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Other SSH key previews are running; try again in a moment",
            headers={"Retry-After": "5"},
        )
    try:
        result = ssh_key_preview.preview(text, payload.extra_vars)
    finally:
        preview_slots.release()

    sources = result.sources
    audit.record(
        db,
        "run.ssh_keys_preview",
        actor=user,
        target_type="playbook",
        target_id=playbook_id,
        target_name=playbook_name,
        ip=client_ip(request),
        project_id=project_id,
        detail={
            "commit": commit,
            "hosts": result.hosts,
            "sources": len(sources),
            "keys": sum(len(s.keys) for s in sources),
            "not_shown": sum(1 for s in sources if s.status != "ok"),
        },
    )
    db.commit()
    return SshKeyPreviewOut(
        playbook_id=playbook_id,
        commit=commit,
        sources=[asdict(s) for s in sources],
        notes=result.notes,
    )

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..config import get_settings
from ..errors import PlatformError
from ..models import Artifact
from ..util import sha256_hex


def root() -> Path:
    p = Path(get_settings().data_dir) / "artifacts"
    p.mkdir(parents=True, exist_ok=True)
    return p


def write(
    s: Session, *, mission_id: uuid.UUID, task_id: uuid.UUID, agent: str, kind: str, name: str,
    content: str | bytes, mime_type: str = "text/markdown", trust: str = "internal", metadata: dict | None = None,
) -> Artifact:
    data = content.encode("utf-8") if isinstance(content, str) else content
    version = (s.execute(select(func.max(Artifact.version)).where(
        Artifact.mission_id == mission_id, Artifact.name == name)).scalar() or 0) + 1
    aid = uuid.uuid4()
    folder = root() / str(mission_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{aid}.bin"
    path.write_bytes(data)
    art = Artifact(id=aid, mission_id=mission_id, task_id=task_id, produced_by=agent, kind=kind, name=name,
                   version=version, uri=f"file://{path.resolve()}", sha256=sha256_hex(data), size_bytes=len(data),
                   mime_type=mime_type, trust=trust, metadata_=metadata or {})
    s.add(art)
    s.flush()
    audit.append(s, actor_id=agent, action="artifact.created", entity_type="artifact", entity_id=aid,
                 mission_id=mission_id, after={"kind": kind, "name": name, "version": version,
                                               "sha256": art.sha256, "trust": trust})
    return art


def read_bytes(art: Artifact) -> bytes:
    path = Path(art.uri.removeprefix("file://"))
    data = path.read_bytes()
    if sha256_hex(data) != art.sha256:
        raise PlatformError(f"intégrité de l'artefact {art.id} compromise (sha256)", code="artifact_tampered")
    return data


def read_text(art: Artifact) -> str:
    return read_bytes(art).decode("utf-8", errors="replace")

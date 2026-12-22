from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from .models import ProjectData

BASE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = BASE_DIR / "workspace_projects"
WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)


def get_project_dir(project_id: str) -> Path:
    safe_id = "".join(ch for ch in project_id if ch.isalnum() or ch in ("-", "_"))
    if not safe_id:
        raise ValueError("Invalid project_id")
    return WORKSPACE_DIR / safe_id


def create_project(name: str = "未命名复刻项目") -> ProjectData:
    project_id = f"proj_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    pdir = get_project_dir(project_id)
    for sub in ("source", "shots", "keyframes", "assets", "edited_frames", "flow_outputs", "exports"):
        (pdir / sub).mkdir(parents=True, exist_ok=True)

    proj = ProjectData(project_id=project_id, name=name)
    save_project(proj)
    return proj


def save_project(proj: ProjectData) -> ProjectData:
    proj.updated_at = datetime.now(timezone.utc).isoformat()
    pdir = get_project_dir(proj.project_id)
    pdir.mkdir(parents=True, exist_ok=True)
    meta_file = pdir / "project.json"
    tmp_file = pdir / "project.json.tmp"
    tmp_file.write_text(proj.model_dump_json(indent=2), encoding="utf-8")
    tmp_file.replace(meta_file)
    return proj


def load_project(project_id: str) -> ProjectData:
    pdir = get_project_dir(project_id)
    meta_file = pdir / "project.json"
    if not meta_file.exists():
        raise FileNotFoundError(f"Project not found: {project_id}")
    raw = json.loads(meta_file.read_text(encoding="utf-8"))
    return ProjectData.model_validate(raw)


def list_projects() -> List[ProjectData]:
    projects: List[ProjectData] = []
    if not WORKSPACE_DIR.exists():
        return projects
    for entry in sorted(WORKSPACE_DIR.iterdir(), reverse=True):
        meta_file = entry / "project.json"
        if entry.is_dir() and meta_file.exists():
            try:
                projects.append(load_project(entry.name))
            except Exception:
                continue
    return projects


def delete_project(project_id: str) -> None:
    pdir = get_project_dir(project_id)
    if pdir.exists():
        shutil.rmtree(pdir)


def resolve_project_file(project_id: str, rel_path: Optional[str]) -> Optional[Path]:
    if not rel_path:
        return None
    pdir = get_project_dir(project_id).resolve()
    target = (pdir / rel_path).resolve()
    if not str(target).startswith(str(pdir)):
        raise ValueError("Path escapes project directory")
    return target

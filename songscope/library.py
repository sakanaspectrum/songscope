"""Explicit, bounded local snapshots. Manifest replacement is the commit point."""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import stem_learning

TOPICS = {"melody", "structure", "groove"}
MAX_PROJECTS = 30
IDENTIFIER = re.compile(r"[0-9a-f]{32}\Z")


class LibraryFull(ValueError):
    pass


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("存档 ID 必须为 UUID hex。")
    return value


def validate_notebook(value, duration):
    if (not isinstance(value, dict) or set(value) - {"topic", "clips", "notes", "checked", "revealed"}
            or isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration <= 0):
        raise ValueError("学习笔记格式无效。")
    note = {"topic": "melody", "clips": {}, "notes": "", "checked": [], "revealed": False, **copy.deepcopy(value)}
    if not isinstance(note["topic"], str) or note["topic"] not in TOPICS:
        raise ValueError("学习主题无效。")
    if not isinstance(note["notes"], str) or len(note["notes"]) > 10000:
        raise ValueError("笔记最多 10000 字。")
    if (not isinstance(note["checked"], list) or len(note["checked"]) > 30
            or any(not isinstance(x, str) or len(x) > 1000 for x in note["checked"])):
        raise ValueError("练习记录最多 30 项字符串。")
    if type(note["revealed"]) is not bool:
        raise ValueError("揭示状态必须为布尔值。")
    clips = note["clips"]
    if not isinstance(clips, dict) or set(clips) - {"a", "b"}:
        raise ValueError("仅支持 A/B 片段。")
    for clip in clips.values():
        if not isinstance(clip, dict) or set(clip) != {"start", "end"}:
            raise ValueError("片段需要开始与结束时间。")
        if any(type(t) not in (int, float) or not math.isfinite(t) for t in clip.values()):
            raise ValueError("片段时间必须为有限数字。")
        if not 0 <= clip["start"] < clip["end"] <= duration:
            raise ValueError("片段超出音频范围。")
    return note


def safe_directory(root: Path, name: str) -> Path:
    identifier(name)
    base = root.resolve()
    target = root / name
    if target.is_symlink() or not target.resolve().is_relative_to(base):
        raise ValueError("存档路径无效。")
    return target


def clean_result(value):
    """Only job output is persisted, never settings or credentials."""
    if isinstance(value, dict):
        return {k: clean_result(v) for k, v in value.items()
                if k.lower() not in {"api_key", "apikey", "authorization", "token", "access_token",
                                     "secret", "password", "credentials", "settings"}}
    if isinstance(value, list):
        return [clean_result(v) for v in value]
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def read_manifest(root: Path, project_id: str):
    directory = safe_directory(root, project_id)
    path = stem_learning.safe_file(directory, "manifest.json")
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("存档元数据过大。")
    value = json.loads(path.read_text(encoding="utf-8"), parse_constant=lambda x: (_ for _ in ()).throw(ValueError("非有限数字")))
    encode(value)
    if (not isinstance(value, dict) or value.get("id") != project_id or value.get("version") != 1
            or not isinstance(value.get("filename"), str) or not isinstance(value.get("updated_at"), str)
            or not isinstance(value.get("result"), dict) or not isinstance(value.get("source_separation"), dict)
            or type(value.get("review_revision")) is not int):
        raise ValueError("存档格式无效。")
    identifier(value["revision"])
    validate_notebook(value["notebook"], value["result"]["duration"])
    separation = value["source_separation"]
    if (separation.get("status") not in {"idle", "ready", "failed", "unavailable"}
            or not isinstance(separation.get("message"), str)
            or separation.get("device") not in (None, "cuda", "cpu")):
        raise ValueError("存档分离状态无效。")
    elapsed = separation.get("elapsed_seconds")
    if elapsed is not None and (type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0):
        raise ValueError("存档耗时无效。")
    return value


def summary(value):
    return {"id": value["id"], "filename": value["filename"],
            "duration": value["result"]["duration"], "updated_at": value["updated_at"]}


def list_projects(root: Path):
    if not root.exists():
        return []
    projects = []
    for item in root.iterdir():
        if IDENTIFIER.fullmatch(item.name) and item.is_dir() and not item.is_symlink():
            try:
                projects.append(summary(read_manifest(root, item.name)))
            except (ValueError, OSError, KeyError, TypeError):
                continue
    return sorted(projects, key=lambda x: x["updated_at"], reverse=True)


def audio_files(job):
    files = ["audio.wav"]
    if job.result.get("separation", {}).get("status") == "ready":
        files.extend(["harmonic.wav", "percussive.wav"])
    try:
        files.append(stem_learning.source_file(job.directory).name)
    except ValueError:
        pass  # Older, already-analyzed jobs can still be archived.
    if job.source_separation["status"] == "ready":
        files.extend(f"source_stems/{kind}.wav" for kind in stem_learning.KINDS)
    return files


def save(root: Path, job, notebook):
    note = validate_notebook(notebook, job.result["duration"])
    root.mkdir(parents=True, exist_ok=True)
    project_id = identifier(job.library_id) if job.library_id else uuid.uuid4().hex
    target = safe_directory(root, project_id)
    exists = target.exists()
    if not exists and sum(bool(IDENTIFIER.fullmatch(p.name)) for p in root.iterdir()) >= MAX_PROJECTS:
        raise LibraryFull("本地存档最多 30 个项目；不会自动删除旧项目。")
    old = read_manifest(root, project_id) if exists else None
    revision = uuid.uuid4().hex
    # New projects are staged out of the UUID namespace; updates write an immutable revision.
    staging = target if exists else root / f".pending-{uuid.uuid4().hex}"
    assets = staging / revision
    assets.mkdir(parents=True)
    temporary_manifest = staging / f".manifest-{uuid.uuid4().hex}.json"
    committed = False
    try:
        for relative in audio_files(job):
            source = stem_learning.safe_file(job.directory, relative)
            destination = assets / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        value = {"version": 1, "id": project_id, "revision": revision, "filename": job.filename,
                 "updated_at": datetime.now(timezone.utc).isoformat(), "result": clean_result(job.result),
                 "source_separation": copy.deepcopy(job.source_separation), "notebook": note,
                 "review_revision": job.review_revision}
        with temporary_manifest.open("w", encoding="utf-8") as handle:
            handle.write(encode(value))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_manifest, staging / "manifest.json")
        if not exists:
            os.replace(staging, target)
        committed = True
        job.library_id = project_id
        if old:
            shutil.rmtree(safe_directory(target, old["revision"]), ignore_errors=True)
        return summary(value)
    finally:
        if not committed:
            temporary_manifest.unlink(missing_ok=True)
            shutil.rmtree(assets if exists else staging, ignore_errors=True)


def restore(root: Path, project_id: str, job):
    value = read_manifest(root, project_id)
    assets = safe_directory(safe_directory(root, project_id), value["revision"])
    job.filename = value["filename"]
    job.result = copy.deepcopy(value["result"])
    separation = value["source_separation"]
    if separation.get("status") not in {"idle", "ready", "failed", "unavailable"}:
        raise ValueError("存档分离状态无效。")
    job.source_separation = stem_learning.state(
        separation["status"], separation.get("message", ""), device=separation.get("device"),
        elapsed_seconds=separation.get("elapsed_seconds"))
    if separation["status"] == "ready":
        job.source_separation["stems"] = [{"id": k, "label": label,
                                            "audio_url": f"/api/source-audio/{job.id}/{k}"}
                                           for k, label in stem_learning.KINDS.items()]
    # Use a fixed audio allowlist; no filenames or paths are taken from the JSON.
    from types import SimpleNamespace
    snapshot = SimpleNamespace(directory=assets, result=job.result, source_separation=job.source_separation)
    for relative in audio_files(snapshot):
        source = stem_learning.safe_file(assets, relative)
        destination = job.directory / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    job.result["audio_url"] = f"/api/audio/{job.id}"
    for stem in job.result.get("separation", {}).get("stems", []):
        if stem.get("id") not in {"harmonic", "percussive"}:
            raise ValueError("存档 HPSS 音轨无效。")
        stem["audio_url"] = f"/api/stems/{job.id}/{stem['id']}"
    job.review_revision = value.get("review_revision", 0)
    job.library_id = project_id
    job.status, job.stage, job.progress = "ready", "已打开本地存档", 100
    return validate_notebook(value["notebook"], job.result["duration"])

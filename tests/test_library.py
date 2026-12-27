import copy
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from songscope import app as server
from songscope import library, stem_learning


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server.app.state, "library_directory", tmp_path / "library", raising=False)
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        def forbidden(*args, **kwargs):
            raise AssertionError("Opening a snapshot must not analyze or call cloud")
        monkeypatch.setattr(server, "request_review", forbidden)
        monkeypatch.setattr(server, "analyze_audio", forbidden)
        monkeypatch.setattr(server.app.state.cloud_pool, "submit", forbidden)
        monkeypatch.setattr(server.app.state.local_pool, "submit", forbidden)
        monkeypatch.setattr(server.app.state.stem_pool, "submit", forbidden)
        yield client


def add_job():
    job_id = uuid.uuid4().hex
    directory = server.app.state.directory / job_id
    directory.mkdir()
    for name in ("audio.wav", "harmonic.wav", "percussive.wav", "source.mp3"):
        (directory / name).write_bytes(b"saved audio " + name.encode())
    (directory / "source_stems").mkdir()
    for kind in stem_learning.KINDS:
        (directory / "source_stems" / f"{kind}.wav").write_bytes(b"stem audio")
    result = {"duration": 20, "audio_url": f"/api/audio/{job_id}", "review": {"text": "existing review"},
              "separation": {"status": "ready", "stems": [{"id": k, "audio_url": f"/api/stems/{job_id}/{k}"}
                                                         for k in ("harmonic", "percussive")]}}
    job = server.Job(job_id, directory, "song.mp3", status="ready", result=result, finished=time.monotonic(), review_revision=3,
                     source_separation=stem_learning.state("ready", device="cpu", stems=[
                         {"id": k, "label": k, "audio_url": f"/api/source-audio/{job_id}/{k}"} for k in stem_learning.KINDS]))
    server.app.state.jobs[job_id] = job
    return job


def notebook():
    return {"topic": "groove", "clips": {"a": {"start": 0, "end": 5}, "b": {"start": 10, "end": 20}},
            "notes": "对比节奏", "checked": ["listen-a", "listen-b"], "revealed": True}


def test_roundtrip_rewrites_all_urls_and_preserves_review(client):
    job = add_job()
    original = copy.deepcopy(job.public())
    assert client.get("/api/library").json() == {"projects": []}
    response = client.post(f"/api/library/{job.id}", json={"notebook": notebook()})
    assert response.status_code == 200
    saved = response.json()
    assert set(saved) == {"id", "filename", "duration", "updated_at"}
    assert job.library_id == saved["id"]
    assert len(client.get("/api/library").json()["projects"]) == 1
    opened = client.post(f"/api/library/{saved['id']}/open").json()
    assert opened["notebook"] == notebook() and opened["job_id"] != job.id
    restored = server.app.state.jobs[opened["job_id"]]
    assert restored.status == "ready" and restored.review_revision == 3
    assert restored.result["review"] == original["result"]["review"]
    assert restored.library_id == saved["id"]
    urls = [restored.result["audio_url"]] + [s["audio_url"] for s in restored.result["separation"]["stems"]]
    urls += [s["audio_url"] for s in restored.source_separation["stems"]]
    for url in urls:
        assert restored.id in url and job.id not in url
        assert client.get(url).status_code == 200
    assert (restored.directory / "source.mp3").read_bytes() == (job.directory / "source.mp3").read_bytes()
    assert job.result == original["result"]
    changed = notebook()
    changed["notes"] = "updated"
    assert client.post(f"/api/library/{restored.id}", json={"notebook": changed}).json()["id"] == saved["id"]
    reopened = client.post(f"/api/library/{saved['id']}/open").json()
    assert reopened["notebook"]["notes"] == "updated"
    assert len(client.get("/api/library").json()["projects"]) == 1


@pytest.mark.parametrize("patch", [
    {"unknown": True}, {"topic": "hacking"}, {"topic": []}, {"notes": "x" * 10001},
    {"checked": ["x"] * 31}, {"checked": [1]}, {"revealed": 1},
    {"clips": {"c": {"start": 0, "end": 1}}},
    {"clips": {"a": {"start": -1, "end": 1}}},
    {"clips": {"a": {"start": 0, "end": 20.1}}},
    {"clips": {"a": {"start": 2, "end": 1}}},
    {"clips": {"a": {"start": True, "end": 2}}},
    {"clips": {"a": {"start": "0", "end": 2}}},
    {"clips": {"a": {"start": 0, "end": 1, "path": "../"}}},
])
def test_notebook_validation(client, patch):
    job = add_job()
    value = {**notebook(), **patch}
    assert client.post(f"/api/library/{job.id}", json={"notebook": value}).status_code == 400
    assert not job.library_id
    assert client.get("/api/library").json() == {"projects": []}


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_nonfinite_json_rejected(client, number):
    job = add_job()
    body = '{"notebook":{"clips":{"a":{"start":0,"end":' + number + '}}}}'
    response = client.post(f"/api/library/{job.id}", content=body, headers={"content-type": "application/json"})
    assert response.status_code == 400


def test_payload_and_path_safety(client):
    job = add_job()
    for body in ({"notebook": {}, "api_key": "do not save"}, {}, {"notebook": []}, []):
        assert client.post(f"/api/library/{job.id}", json=body).status_code == 400
    for path in ("not-a-uuid", "..%2Foutside", "C:%5Csecret", "a" * 33, "A" * 32):
        assert client.post(f"/api/library/{path}/open").status_code in {400, 404, 405}
        assert client.post(f"/api/library/{path}", json={"notebook": {}}).status_code in {400, 404, 405}
    assert client.post(f"/api/library/{uuid.uuid4().hex}/open").status_code == 404
    assert len(server.app.state.jobs) == 1
    saved = client.post(f"/api/library/{job.id}", json={"notebook": {}}).json()
    assert client.post(f"/api/library/{saved['id']}/open", json={"unknown": True}).status_code == 400


@pytest.mark.parametrize("status", ["queued", "running", "reviewing"])
def test_saving_busy_job_conflicts(client, status):
    job = add_job()
    if status == "reviewing":
        job.status = status
    else:
        job.source_separation["status"] = status
    assert client.post(f"/api/library/{job.id}", json={"notebook": {}}).status_code == 409
    assert not server.library_directory().exists()


def test_capacity_and_parallel_updates(client, monkeypatch):
    monkeypatch.setattr(library, "MAX_PROJECTS", 2)
    first, second, third = add_job(), add_job(), add_job()
    with ThreadPoolExecutor(max_workers=4) as pool:
        saved = list(pool.map(lambda _: server.save_library_job(first.id, {}), range(4)))
    assert len({s["id"] for s in saved}) == 1
    assert client.post(f"/api/library/{second.id}", json={"notebook": {}}).status_code == 200
    assert client.post(f"/api/library/{third.id}", json={"notebook": {}}).status_code == 409
    assert client.post(f"/api/library/{first.id}", json={"notebook": {"notes": "still editable"}}).status_code == 200
    assert len(client.get("/api/library").json()["projects"]) == 2


def test_failed_update_keeps_previous_snapshot(client, monkeypatch):
    job = add_job()
    saved = client.post(f"/api/library/{job.id}", json={"notebook": notebook()}).json()
    def fail(*args):
        raise OSError("disk full internal path")
    with monkeypatch.context() as patch:
        patch.setattr(library.shutil, "copyfile", fail)
        response = client.post(f"/api/library/{job.id}", json={"notebook": {"notes": "bad update"}})
        assert response.status_code == 503 and "internal path" not in response.text
    assert client.post(f"/api/library/{saved['id']}/open").json()["notebook"] == notebook()


def test_manifest_traversal_and_nonfinite_are_rejected(client):
    job = add_job()
    saved = client.post(f"/api/library/{job.id}", json={"notebook": {}}).json()
    path = server.library_directory() / saved["id"] / "manifest.json"
    original = json.loads(path.read_text(encoding="utf-8"))
    tampered = {**original, "revision": "../outside"}
    path.write_text(json.dumps(tampered), encoding="utf-8")
    assert client.post(f"/api/library/{saved['id']}/open").status_code == 404
    assert client.get("/api/library").json()["projects"] == []
    tampered = {**original, "notebook": {"clips": {"a": {"start": 0, "end": float("nan")}}}}
    path.write_text(json.dumps(tampered), encoding="utf-8")
    assert client.post(f"/api/library/{saved['id']}/open").status_code == 404
    assert len(server.app.state.jobs) == 1


def test_secrets_not_archived_and_listing_does_not_read_audio(client, monkeypatch):
    job = add_job()
    job.result["api_key"] = "secret-never-save"
    job.result["nested"] = {"authorization": "secret-never-save"}
    saved = client.post(f"/api/library/{job.id}", json={"notebook": {}}).json()
    path = server.library_directory() / saved["id"] / "manifest.json"
    assert "secret-never-save" not in path.read_text(encoding="utf-8")
    def forbidden(*args):
        raise AssertionError("listing must not load audio")
    monkeypatch.setattr(library, "audio_files", forbidden)
    assert client.get("/api/library").json()["projects"] == [saved]


def test_failed_initial_save_leaves_no_project(client, monkeypatch):
    job = add_job()
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(library.shutil, "copyfile", fail)
    assert client.post(f"/api/library/{job.id}", json={"notebook": {}}).status_code == 503
    assert not job.library_id
    assert list(server.library_directory().iterdir()) == []


def test_library_rejects_symlink_project(client, tmp_path):
    root = server.library_directory()
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    project_id = uuid.uuid4().hex
    try:
        (root / project_id).symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks require host permission")
    assert client.post(f"/api/library/{project_id}/open").status_code == 404
    assert client.get("/api/library").json() == {"projects": []}
    assert outside.exists()

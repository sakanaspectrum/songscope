import json
import subprocess
import time
import uuid
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songscope import app as server
from songscope import stem_learning


class DeferredPool:
    def __init__(self):
        self.calls = []

    def submit(self, fn, *args):
        self.calls.append((fn, args))

    def execute(self):
        fn, args = self.calls.pop(0)
        fn(*args)


@pytest.fixture
def client():
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        yield client


def add_job():
    job_id = uuid.uuid4().hex
    directory = server.app.state.directory / job_id
    directory.mkdir()
    sf.write(directory / "source.wav", np.zeros((3 * 44100, 2)), 44100, subtype="FLOAT")
    job = server.Job(job_id, directory, "song.wav", status="ready", finished=time.monotonic(),
                     result={"duration": 3, "review": {"kept": True}, "separation": {"status": "ready", "stems": []}})
    server.app.state.jobs[job_id] = job
    return job


def mock_worker(command, **kwargs):
    assert kwargs["timeout"] == 1800 and kwargs["check"]
    assert Path(command[command.index("--source") + 1]).name == "source.wav"
    output = Path(command[command.index("--output") + 1])
    for kind in stem_learning.KINDS:
        sf.write(output / f"{kind}.wav", np.zeros((3 * 44100, 2)), 44100, subtype="FLOAT")
    (output / "result.json").write_text(json.dumps({"device": "cuda"}), encoding="utf-8")


def prepare(monkeypatch):
    pool = DeferredPool()
    monkeypatch.setattr(server.app.state, "stem_pool", pool)
    monkeypatch.setattr(stem_learning, "capability", lambda root: stem_learning.state())
    monkeypatch.setattr(stem_learning.subprocess, "run", mock_worker)
    return pool


def test_idempotent_status_isolated_and_whitelist(client, monkeypatch):
    pool = prepare(monkeypatch)
    job = add_job()
    original = job.result.copy()
    job.status, job.stage, job.review_revision = "reviewing", "cloud", 4
    endpoint = f"/api/source-separation/{job.id}"
    assert client.get(endpoint).json()["status"] == "idle"
    assert client.post(endpoint).json()["status"] == "queued"
    assert client.post(endpoint).json()["status"] == "queued"
    assert len(pool.calls) == 1
    pool.execute()
    result = client.get(endpoint).json()
    assert result["status"] == "ready" and result["device"] == "cuda"
    assert len(result["stems"]) == 4
    assert client.post(endpoint).json() == result
    assert not pool.calls
    assert job.status == "reviewing" and job.stage == "cloud" and job.review_revision == 4
    assert job.result == original
    assert client.get(f"/api/jobs/{job.id}").json()["source_separation"] == result
    assert client.get(f"/api/source-audio/{job.id}/vocals").status_code == 200
    for kind in ("harmonic", "source.wav", "result.json", "secret", "..%2Fvocals"):
        assert client.get(f"/api/source-audio/{job.id}/{kind}").status_code == 404


def test_queue_limit_ttl_and_result_guard(client, monkeypatch):
    prepare(monkeypatch)
    jobs = [add_job() for _ in range(3)]
    for job in jobs[:2]:
        assert client.post(f"/api/source-separation/{job.id}").json()["status"] == "queued"
        job.finished = time.monotonic() - server.JOB_TTL - 1
    jobs[1].source_separation["status"] = "running"
    server.clean_expired()
    assert all(j.id in server.app.state.jobs and j.directory.exists() for j in jobs)
    assert client.post(f"/api/source-separation/{jobs[2].id}").status_code == 429
    jobs[2].result = None
    assert client.post(f"/api/source-separation/{jobs[2].id}").status_code == 409
    assert client.get(f"/api/source-audio/{jobs[0].id}/vocals").status_code == 404
    jobs[0].source_separation["status"] = "failed"
    server.clean_expired()
    assert jobs[0].id not in server.app.state.jobs


def test_failure_requires_explicit_retry(client, monkeypatch):
    pool = prepare(monkeypatch)
    job = add_job()
    endpoint = f"/api/source-separation/{job.id}"
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired("private path and secret", 1800)
    monkeypatch.setattr(stem_learning.subprocess, "run", fail)
    client.post(endpoint)
    pool.execute()
    response = client.get(endpoint)
    assert response.json()["status"] == "failed" and "secret" not in response.text
    assert not pool.calls and not (job.directory / "source_stems").exists()
    assert job.status == "ready"
    monkeypatch.setattr(stem_learning.subprocess, "run", mock_worker)
    assert client.post(endpoint).json()["status"] == "queued"
    pool.execute()
    assert client.get(endpoint).json()["status"] == "ready"


def test_capability_never_downloads_and_missing_source(client, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ROOT", tmp_path)
    assert client.get("/api/separation-capability").json()["status"] == "unavailable"
    executable = stem_learning.python_path(tmp_path)
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"placeholder")
    assert stem_learning.capability(tmp_path)["status"] == "unavailable"
    repo = tmp_path / "models" / "demucs"
    repo.mkdir(parents=True)
    (repo / "955717e8-test.th").write_bytes(b"local")
    assert stem_learning.capability(tmp_path)["status"] == "unavailable"
    (repo / "htdemucs.yaml").write_text("models: ['955717e8']", encoding="utf-8")
    assert stem_learning.capability(tmp_path)["status"] == "idle"
    job = add_job()
    (job.directory / "source.wav").unlink()
    assert client.post(f"/api/source-separation/{job.id}").json()["status"] == "unavailable"


def test_original_retained_only_on_success(client, monkeypatch):
    job = add_job()
    (job.directory / "source.wav").unlink()
    source = job.directory / "upload.flac"
    source.write_bytes(b"original multichannel audio")
    def analyze(path, target, *args):
        target.write_bytes(b"22k mono proxy")
        return {"duration": 3, "separation": {"stems": []}}
    monkeypatch.setattr(server, "analyze_audio", analyze)
    server.run_local(job, source)
    assert (job.directory / "source.flac").read_bytes() == b"original multichannel audio"
    assert not source.exists()
    other = add_job()
    (other.directory / "source.wav").unlink()
    failed = other.directory / "upload.mp3"
    failed.write_bytes(b"invalid")
    def fail(*args):
        raise ValueError("invalid")
    monkeypatch.setattr(server, "analyze_audio", fail)
    server.run_local(other, failed)
    assert other.status == "failed" and not failed.exists()
    assert not list(other.directory.glob("source.*"))


@pytest.mark.parametrize("problem", ["length", "nan", "pcm", "unsynced"])
def test_reject_invalid_worker_audio(client, monkeypatch, problem):
    pool = prepare(monkeypatch)
    job = add_job()
    def bad_worker(command, **kwargs):
        mock_worker(command, **kwargs)
        output = Path(command[command.index("--output") + 1])
        length = 44000 if problem == "length" else 132301 if problem == "unsynced" else 132300
        audio = np.zeros((length, 2))
        if problem == "nan":
            audio[0] = np.nan
        sf.write(output / "vocals.wav", audio, 44100, subtype="PCM_16" if problem == "pcm" else "FLOAT")
    monkeypatch.setattr(stem_learning.subprocess, "run", bad_worker)
    client.post(f"/api/source-separation/{job.id}")
    pool.execute()
    assert job.source_separation["status"] == "failed"
    assert not (job.directory / "source_stems").exists()


def test_job_default_state_not_shared(client):
    first, second = add_job(), add_job()
    first.source_separation["status"] = "running"
    assert second.source_separation["status"] == "idle"


def test_worker_help_without_ml_environment():
    import sys
    result = subprocess.run([sys.executable, str(server.ROOT / "tools" / "separate_worker.py"), "--help"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "--repo" in result.stdout


@pytest.mark.parametrize("suffix", [".wav", ".flac"])
def test_worker_normalizes_unusual_sample_rates_before_model_loading(tmp_path, monkeypatch, suffix):
    import sys
    from types import SimpleNamespace
    from tools import separate_worker

    source = tmp_path / f"unusual{suffix}"
    sf.write(source, np.zeros((4 * 48001, 1)), 48001)
    output = tmp_path / "stems"
    for name, value in {
        "torch": SimpleNamespace(),
        "julius": SimpleNamespace(),
        "demucs": SimpleNamespace(),
        "demucs.apply": SimpleNamespace(apply_model=None),
        "demucs.htdemucs": SimpleNamespace(HTDemucs=None),
        "demucs.pretrained": SimpleNamespace(get_model=None),
    }.items():
        monkeypatch.setitem(sys.modules, name, value)
    original_info = sf.info

    def inspect_decoded(path):
        info = original_info(path)
        assert Path(path) == output / "decoded.wav"
        assert info.samplerate == 44100 and info.channels == 2
        assert abs(info.duration - 4) < .001
        raise RuntimeError("decode verified before inference")

    monkeypatch.setattr(sf, "info", inspect_decoded)
    with pytest.raises(RuntimeError, match="decode verified before inference"):
        separate_worker.separate(source, output, tmp_path)
    assert not (output / "decoded.wav").exists()


def test_cloud_completion_does_not_replace_source_state(client, monkeypatch):
    job = add_job()
    job.source_separation = stem_learning.state("running")
    source_state = job.source_separation.copy()
    monkeypatch.setattr(server, "request_review", lambda *args: ({"text": "mock review"}, {"sampled": 3}))
    server.run_cloud(job, object())
    assert job.source_separation == source_state
    assert job.result["review"] == {"text": "mock review"}


def test_source_audio_rejects_symlink_escape(client, tmp_path):
    job = add_job()
    job.source_separation = stem_learning.state("ready")
    (job.directory / "source_stems").mkdir()
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"private outside data")
    try:
        (job.directory / "source_stems" / "vocals.wav").symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks require host permission")
    assert client.get(f"/api/source-audio/{job.id}/vocals").status_code == 404

import asyncio
import base64
import io
import json
import shutil
import subprocess
import threading
import time

import httpx
import imageio_ffmpeg
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from pydantic import ValidationError

from songscope import app as server, audio_analysis, cloud_review
from songscope.sampling import sampling_plan
from songscope.separation import separate_hpss
from songscope.audio_analysis import SAMPLE_RATE, analyze_audio, decode_audio, demo_audio
from songscope.cloud_review import ReviewRequest, public_endpoint, request_review, sample_clips, validate_review
from tools.validate_batch import evidence_errors, run_batch


@pytest.fixture(scope="module")
def demo_path(tmp_path_factory):
    folder = tmp_path_factory.mktemp("audio")
    path = folder / "demo.wav"
    path.write_bytes(demo_audio())
    return path


@pytest.fixture(scope="module")
def local_result(demo_path):
    result = analyze_audio(demo_path, demo_path.parent / "normalized.wav", "demo.wav", lambda *args: None)
    return result


def review_body():
    return {"summary": "合成音频中的周期性节奏和音区变化。", "dimensions": [
        {"name": name, "assessment": "可听见规则的音符事件；不推断真实乐器。", "evidence_ids": ["S1"], "certainty": "存疑"}
        for name in ["曲风", "配器", "旋律走向"]],
        "moments": [{"start": 2, "end": 5, "observation": "重复音型", "interpretation": "形成稳定推进"}],
        "limitations": ["合成测试音频，不用于验证专业乐评水平。"]}


def test_legacy_moment_defaults_to_empty_educational_fields():
    body = review_body()
    moment = cloud_review.Moment.model_validate(body["moments"][0])
    assert moment.dimension == moment.concept == ""
    result = {"segments": [{"id": "S1", "start": 0, "end": 16}]}
    review = validate_review(json.dumps(body), result, [{"start": 0, "end": 16}])
    assert review["moments"] == [{**body["moments"][0], "dimension": "", "concept": ""}]


@pytest.mark.parametrize("dimension", ["", "曲风", "旋律走向", "节奏律动", "段落与编曲", "配器与音色", "声音制作"])
@pytest.mark.parametrize("concept", ["", "重复音型是相似旋律轮廓的再次出现；此处主奏短句反复出现。", "音" * 300])
def test_moment_educational_fields_accept_allowed_values(dimension, concept):
    body = {**review_body()["moments"][0], "dimension": dimension, "concept": concept}
    assert cloud_review.Moment.model_validate(body).model_dump() == body


@pytest.mark.parametrize("updates", [
    {"dimension": "和声"}, {"dimension": " 旋律走向 "}, {"dimension": None}, {"dimension": 1},
    {"concept": "音" * 301}, {"concept": None}, {"concept": 1},
])
def test_moment_educational_fields_reject_invalid_values(updates):
    with pytest.raises(ValidationError):
        cloud_review.Moment.model_validate({**review_body()["moments"][0], **updates})


@pytest.mark.parametrize("start,end,expected_end", [(2, 5, 5), (10, 16.005, 16), (10, 16.3, 16), (7, 9, 9)])
def test_review_preserves_educational_fields_through_normalization_and_clamping(start, end, expected_end):
    body = review_body()
    body["moments"][0].update(start=start, end=end, dimension="旋律走向",
                              concept="重复是相似音型再次出现；此处主奏短句反复出现。")
    body["dimensions"][0].update(certainty="不确定", evidence_ids=[" s1 ", "S1"])
    raw = "以下是分析：\n```json\n" + json.dumps(body, ensure_ascii=False) + "\n```"
    result = {"segments": [{"id": "S1", "start": 0, "end": 32}]}
    review = validate_review(raw, result, [{"start": 0, "end": 8}, {"start": 8, "end": 16}])
    assert review["moments"] == [{**body["moments"][0], "end": expected_end}]
    assert review["dimensions"][0]["certainty"] == "存疑"
    assert review["dimensions"][0]["evidence_ids"] == ["S1"]
    assert any("收缩" in item for item in review["limitations"]) == (end != expected_end)
    assert any("未经专业人员核验" in item for item in review["limitations"])
    assert any("单声道代理音频" in item for item in review["limitations"])


@pytest.mark.parametrize("start,end", [(17, 18), (15, 25), (5, 5), (6, 5)])
def test_educational_moments_still_reject_gaps_and_invalid_ranges(start, end):
    body = review_body()
    body["moments"][0].update(start=start, end=end, dimension="段落与编曲",
                              concept="对比可能带来释放感；仍须有实际采样支持。")
    result = {"segments": [{"id": "S1", "start": 0, "end": 32}]}
    with pytest.raises(ValueError, match="采样范围"):
        validate_review(json.dumps(body), result, [{"start": 0, "end": 16}, {"start": 24, "end": 32}])


@pytest.mark.parametrize("count", [0, 1, 12, 13])
def test_educational_moments_preserve_optional_count_and_size_limits(count):
    body = review_body()
    body["moments"] = [{**body["moments"][0], "dimension": "旋律走向", "concept": ""}] * count
    result = {"segments": [{"id": "S1", "start": 0, "end": 16}]}
    raw = json.dumps(body)
    coverage = [{"start": 0, "end": 16}]
    if count > 12:
        with pytest.raises(ValueError, match="结构化评价"):
            validate_review(raw, result, coverage)
    else:
        assert len(validate_review(raw.ljust(50000), result, coverage)["moments"]) == count
        with pytest.raises(ValueError, match="过长"):
            validate_review(raw.ljust(50001), result, coverage)


def test_local_analysis_has_real_evidence(local_result):
    assert local_result["duration"] == 32
    assert abs(local_result["metrics"]["bpm"] - 120) < 6
    assert local_result["metrics"]["key_candidate"] == "C 大调"
    assert len(local_result["waveform"]) == 900
    assert local_result["separation"]["status"] == "ready"
    assert local_result["separation"]["method"] == "HPSS"
    assert local_result["music_tags"]["status"] in {"ready", "unavailable"}
    assert local_result["sampling_plan"] == [{"start": 0, "end": 16}, {"start": 16, "end": 32}]
    assert local_result["segments"][0]["start"] == 0
    assert local_result["segments"][-1]["end"] == 32
    assert local_result["review"] is None
    assert local_result["coverage"] == []
    json.dumps(local_result, allow_nan=False)


@pytest.mark.parametrize("field,value", [
    ("sampling_plan", [{"start": 0, "end": 1000}]),
    ("music_tags", {"status": "ready", "labels": [{"label": "bad", "score": 1.5}], "segments": []}),
    ("music_tags", {"status": "ready", "labels": [], "segments": [{"start": 30, "end": 40, "labels": [{"label": "bad-time", "score": 0.5}]}]}),
    ("separation", {"status": "ready", "stems": []}),
])
def test_batch_checks_reject_invalid_new_evidence(local_result, field, value):
    assert evidence_errors({**local_result, field: value})


@pytest.mark.parametrize("seconds", [3, 16.001, 32, 95, 96, 97, 600])
def test_sampling_budget_and_bounds(tmp_path, seconds):
    path = tmp_path / "test.wav"
    sf.write(path, np.zeros(round(seconds * SAMPLE_RATE), dtype=np.float32), SAMPLE_RATE)
    clips, coverage = sample_clips(path)
    assert coverage == sampling_plan(round(seconds * SAMPLE_RATE), SAMPLE_RATE)
    assert 1 <= len(clips) <= 4
    assert sum(clip["end"] - clip["start"] for clip in coverage) <= 96.01
    assert all(0 <= c["start"] < c["end"] <= seconds + 0.01 for c in coverage)
    assert all(c["end"] - c["start"] <= 24.01 for c in coverage)
    assert all(coverage[i]["end"] <= coverage[i + 1]["start"] for i in range(len(coverage) - 1))


@pytest.mark.parametrize("kind", ["silent", "short", "corrupt", "too_long"])
def test_bad_audio_rejected(tmp_path, kind):
    path = tmp_path / "bad.wav"
    if kind == "corrupt":
        path.write_bytes(b"not music")
    else:
        seconds = 1 if kind == "short" else 601 if kind == "too_long" else 4
        y = np.zeros(SAMPLE_RATE * seconds, dtype=np.float32)
        if kind != "silent":
            y[:] = 0.1
        sf.write(path, y, SAMPLE_RATE)
    with pytest.raises(ValueError):
        decode_audio(path, tmp_path / "decoded.wav")


@pytest.mark.parametrize("seconds", [3, 32.17])
def test_hpss_stems_reconstruct_mix_across_chunks(tmp_path, seconds):
    t = np.arange(round(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    y = (0.12 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    y[::SAMPLE_RATE // 2] += 0.4
    result = separate_hpss(y, SAMPLE_RATE, tmp_path)
    harmonic, sr = sf.read(tmp_path / "harmonic.wav", dtype="float32")
    percussive, _ = sf.read(tmp_path / "percussive.wav", dtype="float32")
    assert result["status"] == "ready"
    assert len(harmonic) == len(percussive) == len(y)
    assert sr == SAMPLE_RATE
    assert np.allclose(harmonic + percussive, y, atol=2e-6)
    assert np.mean(harmonic ** 2) > np.mean(percussive ** 2)


def test_hpss_routes_sparse_impulses_to_percussive(tmp_path):
    y = np.zeros(SAMPLE_RATE * 4, dtype="float32")
    y[::SAMPLE_RATE // 2] = 0.7
    separate_hpss(y, SAMPLE_RATE, tmp_path)
    harmonic, _ = sf.read(tmp_path / "harmonic.wav")
    percussive, _ = sf.read(tmp_path / "percussive.wav")
    assert np.sum(percussive ** 2) > 5 * np.sum(harmonic ** 2)


def test_separation_failure_keeps_basic_evidence(tmp_path, demo_path, monkeypatch):
    def fail(*args):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(audio_analysis, "separate_hpss", fail)
    result = analyze_audio(demo_path, tmp_path / "audio.wav", "demo.wav", lambda *args: None)
    assert result["separation"]["status"] == "failed"
    assert result["separation"]["stems"] == []
    assert evidence_errors(result) == []


def test_quiet_fractional_audio_has_finite_metrics(tmp_path):
    path = tmp_path / "quiet.wav"
    t = np.arange(round(16.001 * SAMPLE_RATE)) / SAMPLE_RATE
    sf.write(path, 0.0001 * np.sin(2 * np.pi * 440 * t), SAMPLE_RATE, subtype="FLOAT")
    result = analyze_audio(path, tmp_path / "normalized.wav", path.name, lambda *args: None)
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("payload", [
    {"provider": "openai", "api_key": "sk-not-a-real-key", "model": "gpt-audio", "consent": False},
    {"provider": "gemini", "api_key": "sk-not-a-real-key", "model": "../bad", "consent": True},
    {"provider": "unknown", "api_key": "sk-not-a-real-key", "model": "anything", "consent": True},
])
def test_bad_cloud_config_rejected(payload):
    with pytest.raises(ValidationError):
        ReviewRequest.model_validate(payload)


@pytest.mark.parametrize("url", ["http://example.com", "https://127.0.0.1", "https://[::1]", "https://key@example.com", "https://example.com?key=secret"])
def test_unsafe_cloud_endpoints_rejected(url):
    with pytest.raises(ValueError):
        public_endpoint(url)


def test_review_rejects_unsupported_evidence(local_result):
    body = review_body()
    body["dimensions"][0]["evidence_ids"] = ["S999"]
    with pytest.raises(ValueError, match="证据"):
        validate_review(json.dumps(body), local_result, [{"start": 0, "end": 24}])


@pytest.mark.parametrize("evidence_ids,accepted", [
    (["S1", "S3"], True), ([], True), (["S2"], False), (["S999"], False),
])
def test_review_evidence_ids_follow_sample_overlap(evidence_ids, accepted):
    result = {"segments": [{"id": "S1", "start": 0, "end": 24},
                           {"id": "S2", "start": 24, "end": 48},
                           {"id": "S3", "start": 48, "end": 80}]}
    coverage = [{"start": 0, "end": 24}, {"start": 48, "end": 72}]
    body = review_body()
    body["dimensions"][0]["evidence_ids"] = evidence_ids
    if accepted:
        assert validate_review(json.dumps(body), result, coverage)["dimensions"][0]["evidence_ids"] == evidence_ids
    else:
        with pytest.raises(ValueError, match="证据"):
            validate_review(json.dumps(body), result, coverage)


def test_review_rejects_unsampled_moment(local_result):
    body = review_body()
    body["moments"][0].update(start=23, end=27)
    with pytest.raises(ValueError, match="采样范围"):
        validate_review(json.dumps(body), local_result, [{"start": 0, "end": 24}, {"start": 28, "end": 32}])


def test_review_accepts_contiguous_sampling_seam(local_result):
    body = review_body()
    body["moments"][0].update(start=15, end=17)
    review = validate_review(json.dumps(body), local_result, [{"start": 0, "end": 16}, {"start": 16, "end": 32}])
    assert review["moments"][0]["start"] == 15
    assert review["moments"][0]["end"] == 17


def test_review_clamps_small_overrun_and_records_it(local_result):
    body = review_body()
    body["moments"][0].update(start=10, end=16.3)
    review = validate_review(json.dumps(body), local_result, [{"start": 0, "end": 16}])
    assert review["moments"][0]["start"] == 10
    assert review["moments"][0]["end"] == 16
    assert any("收缩" in item for item in review["limitations"])


def test_review_parses_leading_text_fence_and_normalizes_labels(local_result):
    body = review_body()
    body["dimensions"][0]["certainty"] = "不确定"
    body["dimensions"][0]["evidence_ids"] = [" s1 "]
    raw = "以下是分析：\n```json\n" + json.dumps(body, ensure_ascii=False) + "\n```"
    review = validate_review(raw, local_result, [{"start": 0, "end": 16}])
    assert review["dimensions"][0]["certainty"] == "存疑"
    assert review["dimensions"][0]["evidence_ids"] == ["S1"]


@pytest.mark.parametrize("provider", ["gemini", "openai"])
def test_cloud_payload_and_parsing_mocked(monkeypatch, demo_path, local_result, provider):
    original_client = httpx.Client
    captured = {}
    def handler(request):
        captured.update(json.loads(request.content))
        body = json.dumps(review_body(), ensure_ascii=False)
        if provider == "gemini":
            payload = {"candidates": [{"content": {"parts": [{"text": body}]}}]}
        else:
            payload = {"choices": [{"message": {"content": body}}]}
        return httpx.Response(200, json=payload)
    monkeypatch.setattr(cloud_review.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(cloud_review, "public_endpoint", lambda url: url)
    config = ReviewRequest(provider=provider, api_key="sk-not-a-real-key", model="gemini-2.5-flash" if provider == "gemini" else "gpt-audio", consent=True)
    tagged_result = {**local_result, "music_tags": {"status": "ready", "model": "test-model",
        "labels": [{"label": "global-only", "score": 0.7}], "limitations": ["test"],
        "segments": [{"start": 0, "end": 2, "labels": [{"label": "covered", "score": 0.5}]},
                     {"start": 33, "end": 35, "labels": [{"label": "outside", "score": 0.9}]}]}}
    review, coverage = request_review(demo_path, tagged_result, config)
    assert review["summary"] == review_body()["summary"]
    assert len(coverage) == 2
    if provider == "gemini":
        parts = captured["contents"][0]["parts"]
        assert sum("inlineData" in part for part in parts) == 2
    else:
        parts = captured["messages"][1]["content"]
        assert sum(part["type"] == "input_audio" for part in parts) == 2
    context = json.loads(parts[0]["text"].split("\n", 1)[1])
    assert len(context["music_tags"]["segments"]) == 1
    assert context["music_tags"]["segments"][0]["labels"][0]["label"] == "covered"
    assert "labels" not in context["music_tags"]
    assert "not-a-real-key" not in json.dumps(review)


def test_tagging_failure_keeps_signal_analysis(monkeypatch, demo_path, tmp_path):
    def fail(*args):
        raise RuntimeError("private model details")
    monkeypatch.setattr(audio_analysis, "analyze_tags", fail)
    result = analyze_audio(demo_path, tmp_path / "audio.wav", "demo.wav", lambda *args: None)
    assert result["music_tags"]["status"] == "failed"
    assert result["music_tags"]["labels"] == []
    assert "private model details" not in json.dumps(result)
    assert evidence_errors(result) == []


def wait_for_job(client, job_id):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"ready", "failed"}:
            return job
        threading.Event().wait(0.1)
    pytest.fail("job timed out")


def test_segments_expose_melody_direction_and_chroma_similarity(local_result):
    segments = local_result["segments"]
    assert len(segments) >= 2
    for segment in segments:
        assert segment["melody_direction"] in {"上行", "下行", "平稳", "起伏", "数据不足"}
        assert "pitch_span_semitones" in segment
        assert segment["similar_segment"] in {other["id"] for other in segments if other is not segment}
        assert 0 <= segment["similarity"] <= 1
        assert not any(isinstance(value, np.ndarray) for value in segment.values())


def test_shutdown_endpoint_requires_desktop_launcher():
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/shutdown").status_code == 409
        event = threading.Event()
        server.app.state.shutdown_event = event
        try:
            assert client.post("/api/shutdown", headers={"Origin": "https://example.com"}).status_code == 403
            response = client.post("/api/shutdown", headers={"Origin": "http://127.0.0.1"})
            assert response.status_code == 200
            assert response.json() == {"status": "stopping"}
            assert event.is_set()
        finally:
            del server.app.state.shutdown_event


def test_api_upload_review_failure_and_privacy(demo_path, monkeypatch):
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/").status_code == 200
        assert "text/css" in client.get("/style.css").headers["content-type"]
        assert "javascript" in client.get("/app.js").headers["content-type"]
        assert client.post("/api/analyze", files={"file": ("empty.wav", b"")}).status_code == 400
        assert client.post("/api/analyze", files={"file": ("bad.exe", b"x")}).status_code == 400
        assert client.post("/api/analyze", headers={"Origin": "https://example.com"}, files={"file": ("x.wav", b"x")}).status_code == 403
        assert client.get("/api/jobs/not-existing").status_code == 404
        response = client.post("/api/analyze", files={"file": ("../../demo.wav", demo_path.read_bytes(), "audio/wav")})
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        job = wait_for_job(client, job_id)
        assert job["status"] == "ready", job
        assert job["result"]["filename"] == "demo.wav"
        assert client.get(job["result"]["audio_url"]).headers["content-type"].startswith("audio/wav")
        assert client.get(job["result"]["audio_url"], headers={"Range": "bytes=0-99"}).status_code == 206
        for stem in job["result"]["separation"]["stems"]:
            response = client.get(stem["audio_url"])
            assert response.status_code == 200
            info = sf.info(io.BytesIO(response.content))
            assert info.samplerate == SAMPLE_RATE and info.channels == 1 and info.subtype == "FLOAT"
            assert client.get(stem["audio_url"], headers={"Range": "bytes=0-99"}).status_code == 206
        assert client.get(f"/api/stems/{job_id}/unknown").status_code == 404
        response = client.post(f"/api/review/{job_id}", json={"api_key": "secret-should-not-echo"})
        assert response.status_code == 400
        assert "secret-should-not-echo" not in response.text
        def fail_review(*args):
            raise ValueError("模拟云端不可用")
        monkeypatch.setattr(server, "request_review", fail_review)
        config = {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "sk-not-a-real-key", "consent": True}
        assert client.post(f"/api/review/{job_id}", json=config).status_code == 202
        job = wait_for_job(client, job_id)
        assert job["status"] == "ready"
        assert job["review_error"] == "模拟云端不可用"
        assert job["result"]["review"] is None
        assert "not-a-real-key" not in json.dumps(job)
        temp_directory = server.app.state.directory
    assert not temp_directory.exists()


@pytest.mark.parametrize("case", range(10))
def test_ten_synthetic_inputs_have_consistent_evidence(tmp_path, case):
    seconds = [3, 7.5, 8, 15.99, 16.001, 24, 31.5, 48, 60, 97][case]
    t = np.arange(round(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    frequency = 130.81 * 2 ** (case / 12)
    y = 0.15 * np.sin(2 * np.pi * frequency * t)
    y *= 0.2 + 0.8 * (np.sin(2 * np.pi * (1 + case / 10) * t) > 0)
    if case % 2:
        y += np.random.default_rng(case).normal(0, 0.01, len(t))
    path = tmp_path / f"synthetic-{case}.wav"
    sf.write(path, y, SAMPLE_RATE)
    result = analyze_audio(path, tmp_path / "normalized.wav", path.name, lambda *args: None)
    assert evidence_errors(result) == []


@pytest.mark.parametrize("suffix,codec", [
    (".wav", "pcm_s16le"), (".mp3", "libmp3lame"), (".flac", "flac"),
    (".ogg", "libvorbis"), (".m4a", "aac"), (".aac", "aac"),
])
def test_supported_audio_formats_decode(demo_path, tmp_path, suffix, codec):
    target = tmp_path / ("sample" + suffix)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-i", str(demo_path),
                    "-t", "4", "-c:a", codec, str(target)], check=True, capture_output=True, timeout=30)
    y, sr = decode_audio(target, tmp_path / "decoded.wav")
    assert 3.9 < len(y) / sr < 4.5


def test_playlist_disguised_as_audio_is_rejected(tmp_path):
    path = tmp_path / "playlist.mp3"
    path.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nfile:///missing.wav\n#EXT-X-ENDLIST\n")
    with pytest.raises(ValueError, match="无法解码"):
        decode_audio(path, tmp_path / "decoded.wav")


def test_clips_contain_real_decodable_audio(demo_path):
    clips, _ = sample_clips(demo_path)
    for clip in clips:
        y, sr = sf.read(io.BytesIO(base64.b64decode(clip["data"])))
        assert len(y) / sr == pytest.approx(clip["end"] - clip["start"], abs=0.002)
        assert np.max(np.abs(y)) > 0.01


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 413, 429, 500])
def test_cloud_error_does_not_leak_service_body(monkeypatch, demo_path, local_result, status_code):
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(status_code, text="private-service-details"))
    monkeypatch.setattr(cloud_review.httpx, "Client", lambda **kwargs: original_client(transport=transport))
    config = ReviewRequest(provider="gemini", api_key="sk-not-a-real-key", model="gemini-2.5-flash", consent=True)
    with pytest.raises(ValueError) as error:
        request_review(demo_path, local_result, config)
    assert "private-service-details" not in str(error.value)
    assert "not-a-real-key" not in str(error.value)


def test_successful_cloud_job_preserves_local_evidence(demo_path, monkeypatch):
    def fake_review(path, result, settings):
        _, coverage = sample_clips(path)
        return validate_review(json.dumps(review_body()), result, coverage), coverage
    monkeypatch.setattr(server, "request_review", fake_review)
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        job_id = client.post("/api/analyze", files={"file": ("demo.wav", demo_path.read_bytes())}).json()["job_id"]
        before = wait_for_job(client, job_id)["result"]
        payload = {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "sk-not-a-real-key", "consent": True}
        assert client.post(f"/api/review/{job_id}", json=payload).status_code == 202
        job = wait_for_job(client, job_id)
        assert job["result"]["segments"] == before["segments"]
        assert job["result"]["review"]["summary"] == review_body()["summary"]
        assert job["result"]["coverage"]
        assert job["review_revision"] == 1
        assert job["review_error"] is None


def test_batch_manifest_records_failure_and_listening_gaps(tmp_path, demo_path):
    source = tmp_path / "songs"
    source.mkdir()
    (source / "demo.wav").write_bytes(demo_path.read_bytes())
    (source / "broken.mp3").write_bytes(b"invalid")
    output = tmp_path / "reports"
    summary = run_batch(source, output)
    assert summary["tested_count"] == 2
    assert summary["passed_count"] == 1
    assert not summary["enough_examples"]
    assert all(item["human_listening"] == "待抽听" for item in summary["files"])
    assert (output / "summary.json").is_file()


@pytest.mark.parametrize("chunks,expected_status", [([b"1234", b"5678"], 200), ([b"1234", b"56789"], 413)])
def test_actual_body_limit_before_multipart(chunks, expected_status):
    async def exercise():
        called = []
        sent = []
        messages = iter({"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
                        for i, chunk in enumerate(chunks))
        async def receive():
            return next(messages)
        async def send(message):
            sent.append(message)
        async def application(scope, receive, send):
            called.append(True)
            body = bytearray()
            while True:
                message = await receive()
                body.extend(message["body"])
                if not message["more_body"]:
                    break
            assert bytes(body) == b"".join(chunks)
            await server.JSONResponse({"ok": True})(scope, receive, send)
        middleware = server.RequestSizeLimitMiddleware(application, limit=8)
        await middleware({"type": "http", "method": "POST"}, receive, send)
        assert sent[0]["status"] == expected_status
        assert bool(called) == (expected_status == 200)
    asyncio.run(exercise())


@pytest.fixture
def profile_store(monkeypatch):
    store = {}
    monkeypatch.setattr(server.credentials, "available", lambda: True)
    monkeypatch.setattr(server.credentials, "load_profile", lambda: dict(store["profile"]) if "profile" in store else None)
    monkeypatch.setattr(server.credentials, "save_profile", lambda profile: store.update(profile=dict(profile)))
    monkeypatch.setattr(server.credentials, "delete_profile", lambda: store.pop("profile", None))
    monkeypatch.setattr(cloud_review.socket, "getaddrinfo",
                        lambda host, *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1" if host == "127.0.0.1" else "93.184.216.34", 443))])
    return store


def saved_profile_body():
    return {"provider": "qwen", "model": "qwen3-omni-flash", "api_key": "sk-not-a-real-key",
            "base_url": "https://qwen.example.test/custom/v1"}


def test_cloud_profile_save_restore_delete_without_key_response(profile_store):
    body = saved_profile_body()
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/cloud-profile").json() == {"available": True, "saved": False, "profile": None}
        response = client.post("/api/cloud-profile", json=body)
        assert response.status_code == 200
        assert profile_store["profile"] == body
        assert "api_key" not in response.text and body["api_key"] not in response.text
        assert response.json()["profile"] == {key: value for key, value in body.items() if key != "api_key"}
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/cloud-profile").json() == response.json()
        for _ in range(2):
            deleted = client.delete("/api/cloud-profile")
            assert deleted.status_code == 200 and deleted.json()["saved"] is False
        assert "profile" not in profile_store


@pytest.mark.parametrize("updates", [
    {"base_url": "https://127.0.0.1/v1"}, {"base_url": "http://example.test/v1"},
    {"base_url": "https://qwen.example.test/v1/chat/completions"},
    {"api_key": "short"}, {"api_key": "        "}, {"model": "../bad"}, {"consent": True},
])
def test_cloud_profile_rejects_invalid_or_unsafe_config(profile_store, updates):
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/cloud-profile", json={**saved_profile_body(), **updates})
        assert response.status_code == 400
        assert "sk-not-a-real-key" not in response.text
        assert not profile_store


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_cloud_profile_blocks_cross_origin_mutation(profile_store, method):
    profile_store["profile"] = saved_profile_body()
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        response = client.request(method, "/api/cloud-profile", json=saved_profile_body(),
                                  headers={"Origin": "https://untrusted.example.test"})
        assert response.status_code == 403
        assert profile_store["profile"] == saved_profile_body()


@pytest.mark.parametrize("method,native", [("GET", "load_profile"), ("POST", "save_profile"), ("DELETE", "delete_profile")])
def test_cloud_profile_native_errors_are_redacted(profile_store, monkeypatch, method, native):
    def fail(*args):
        raise RuntimeError("private details sk-not-a-real-key")
    monkeypatch.setattr(server.credentials, native, fail)
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        response = client.request(method, "/api/cloud-profile", json=saved_profile_body())
        assert response.status_code == 503
        assert "private details" not in response.text and "sk-not-a-real-key" not in response.text


def test_cloud_profile_unavailable_is_reported_without_loading(monkeypatch):
    monkeypatch.setattr(server.credentials, "available", lambda: False)
    monkeypatch.setattr(server.credentials, "load_profile", lambda: pytest.fail("must not load credentials"))
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/cloud-profile").json() == {"available": False, "saved": False, "profile": None}


@pytest.mark.parametrize("case", ["saved", "new-model", "trailing-slash", "manual", "other-host", "other-path", "other-provider", "no-consent", "both", "missing", "read-failure"])
def test_review_saved_key_stays_bound_to_endpoint(profile_store, monkeypatch, local_result, case):
    profile_store["profile"] = saved_profile_body()
    calls = []
    def review(path, result, settings):
        calls.append((settings.provider, settings.base_url, settings.api_key.get_secret_value()))
        return review_body(), [{"start": 0, "end": 16}]
    monkeypatch.setattr(server, "request_review", review)
    body = {key: value for key, value in saved_profile_body().items() if key != "api_key"}
    body.update(use_saved_key=True, consent=True)
    if case == "new-model":
        body["model"] = "qwen3.8-omni-flash"
    elif case == "trailing-slash":
        body["base_url"] += "/"
    elif case == "manual":
        body.pop("use_saved_key")
        body["api_key"] = "sk-manual-not-real"
    elif case == "other-host":
        body["base_url"] = "https://other.example.test/custom/v1"
    elif case == "other-path":
        body["base_url"] += "/other"
    elif case == "other-provider":
        body["provider"] = "openai"
    elif case == "no-consent":
        body["consent"] = False
    elif case == "both":
        body["api_key"] = "sk-manual-not-real"
    elif case == "missing":
        profile_store.clear()
    elif case == "read-failure":
        def fail_load():
            raise RuntimeError("private credential error")
        monkeypatch.setattr(server.credentials, "load_profile", fail_load)
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        directory = server.app.state.directory / "saved-key-test"
        directory.mkdir()
        job = server.Job("saved-key-test", directory, "demo.wav", status="ready", result=local_result)
        server.app.state.jobs[job.id] = job
        response = client.post(f"/api/review/{job.id}", json=body)
        if case in {"saved", "new-model", "trailing-slash", "manual"}:
            assert response.status_code == 202
            result = wait_for_job(client, job.id)
            assert result["review_revision"] == 1 and result["review_error"] is None
            assert len(calls) == 1
            assert calls[0][2] == ("sk-manual-not-real" if case == "manual" else "sk-not-a-real-key")
            assert "sk-not-a-real-key" not in json.dumps(result)
        else:
            assert response.status_code == (409 if case == "read-failure" else 400)
            assert calls == [] and job.review_revision == 0
        assert "sk-not-a-real-key" not in response.text


@pytest.mark.skipif(shutil.which("node") is None, reason="JavaScript unit checks require Node.js")
@pytest.mark.parametrize("case", ["failed-save", "rejected-review", "uncertain-review"])
def test_profile_frontend_failure_state(case):
    script = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const caseName = process.argv[2];
const state = {busy: true, operation: 'review', jobId: 'test-job'};
const ui = {provider: {value: 'qwen'}, model: {value: 'test-model'}, base: {value: 'https://qwen.example.test/v1'},
            key: {value: 'dummy-new-key'}, consent: {checked: true}};
const profile = {provider: 'qwen', model: 'test-model', base_url: 'https://qwen.example.test/v1'};
const cloudProfile = {saved: profile, available: true, busy: false, message: ''};
const requests = [];
class RequestError extends Error {constructor(message, kind, status) {super(message); this.kind = kind; this.status = status;}}
const context = {state, ui, cloudProfile, RequestError, AbortSignal,
  usesCompatibleAPI: () => true, object: value => value && typeof value === 'object',
  syncControls: () => {}, setReviewError: () => {}, showMessage: () => {},
  pausePolling: () => {state.pollPaused = true;}, detailMessage: value => value.detail,
  fetch: async (url, options) => {requests.push({url, ...options}); return {ok: false, status: 503,
    json: async () => ({detail: 'Windows credential save failed'})};}};
vm.createContext(context);
vm.runInContext(source.slice(source.indexOf('  function cancelAutomaticReview()'), source.indexOf('  function syncAutoReview()')), context);
vm.runInContext(source.slice(source.indexOf('  function restoreCloudProfile()'), source.indexOf('  async function startReview(')), context);
vm.runInContext(source.slice(source.indexOf('  function submissionFailed('), source.indexOf('  async function startAnalysis()')), context);
(async () => {
  if (caseName === 'failed-save') {
    state.busy = false;
    await context.manageCloudProfile('POST');
    assert.equal(requests.length, 1);
    assert.equal(requests[0].url, '/api/cloud-profile');
    assert.equal(ui.key.value, 'dummy-new-key');
    assert.equal(ui.consent.checked, false);
    assert.equal(cloudProfile.busy, false);
    assert.equal(cloudProfile.saved, profile);
  } else {
    const uncertain = caseName === 'uncertain-review';
    context.submissionFailed(new RequestError('failure', 'http', uncertain ? 503 : 409), 'review');
    assert.equal(state.busy, uncertain);
    assert.equal(state.submissionUncertain, uncertain);
    assert.equal(Boolean(state.pollPaused), uncertain);
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run([shutil.which("node"), "-e", script, str(server.ROOT / "static" / "app.js"), case],
                   check=True, capture_output=True, text=True, timeout=20)


def test_extra_upload_fields_rejected():
    with TestClient(server.app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/analyze", files=[("file", ("valid.wav", b"audio")), ("extra", ("extra.wav", b"other"))])
        assert response.status_code == 400
        assert not server.app.state.jobs


def test_cloud_completion_refreshes_retention(monkeypatch, local_result):
    with TestClient(server.app, base_url="http://127.0.0.1"):
        directory = server.app.state.directory / "retention-test"
        directory.mkdir()
        job = server.Job("retention-test", directory, "demo.wav", finished=time.monotonic() - server.JOB_TTL - 1,
                         status="reviewing", result=local_result)
        server.app.state.jobs[job.id] = job
        monkeypatch.setattr(server, "request_review", lambda *args: (review_body(), [{"start": 0, "end": 16}]))
        settings = ReviewRequest(provider="gemini", api_key="sk-not-a-real-key", model="gemini-2.5-flash", consent=True)
        server.run_cloud(job, settings)
        server.clean_expired()
        assert job.id in server.app.state.jobs
        job.finished -= server.JOB_TTL + 1
        server.clean_expired()
        assert job.id not in server.app.state.jobs


def test_invalid_port_never_echoes_key():
    with pytest.raises(ValueError) as error:
        public_endpoint("https://example.com:sk-not-a-real-key/v1")
    assert "not-a-real-key" not in str(error.value)


@pytest.mark.parametrize("key", ["sk-not-a-real-key", 'test-key-with-"quote'])
def test_cloud_response_echoing_key_is_rejected(monkeypatch, demo_path, local_result, key):
    original_client = httpx.Client
    body = review_body()
    body["summary"] = key
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": json.dumps(body)}]}}]}))
    monkeypatch.setattr(cloud_review.httpx, "Client", lambda **kwargs: original_client(transport=transport))
    settings = ReviewRequest(provider="gemini", api_key=key, model="gemini-2.5-flash", consent=True)
    with pytest.raises(ValueError, match="敏感凭据"):
        request_review(demo_path, local_result, settings)


@pytest.mark.parametrize("address,allowed", [("93.184.216.34", True), ("127.0.0.1", False)])
def test_transport_pins_checked_ip_and_preserves_tls_identity(monkeypatch, address, allowed):
    monkeypatch.setattr(cloud_review.socket, "getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", (address, 443))])
    captured = []
    def handler(self, request):
        captured.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))
        return httpx.Response(200)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handler)
    with cloud_review.PublicHTTPSTransport() as transport:
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        if allowed:
            transport.handle_request(request)
            assert captured == [(address, "api.openai.com", "api.openai.com")]
        else:
            with pytest.raises(ValueError, match="内网"):
                transport.handle_request(request)
            assert not captured


class QwenTestStream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def close(self):
        self.closed = True


def qwen_event(payload):
    return b"data: " + json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\r\n\r\n"


def qwen_delta(content=None, finish_reason=None, **extra):
    delta = dict(extra)
    if content is not None:
        delta["content"] = content
    return qwen_event({"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]})


def qwen_success_stream(body=None):
    raw = json.dumps(review_body() if body is None else body, ensure_ascii=False)
    return qwen_delta(raw) + qwen_delta(finish_reason="stop") + b"data: [DONE]\n\n"


def qwen_test_audio(tmp_path, seconds):
    path = tmp_path / f"qwen-{seconds}.wav"
    frames = round(seconds * SAMPLE_RATE)
    pcm = ((np.arange(frames, dtype=np.int64) * 37) % 50001 - 25000).astype(np.int16)
    sf.write(path, pcm, SAMPLE_RATE, subtype="PCM_16")
    result = {"duration": seconds, "metrics": {},
              "segments": [{"id": "S1", "start": 0, "end": seconds}]}
    return path, result


@pytest.fixture
def qwen_settings():
    return ReviewRequest(provider="qwen", api_key="sk-not-a-real-key", model="qwen3-omni-flash",
                         base_url="https://qwen.example.test/custom/v1/", consent=True)


@pytest.fixture
def qwen_transport(monkeypatch):
    original_client = httpx.Client
    # Keep the real URL validator, but never resolve a real service or use real credentials.
    monkeypatch.setattr(cloud_review.socket, "getaddrinfo",
                        lambda *args, **kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))])

    def install(chunks, status_code=200):
        requests = []
        stream = QwenTestStream(chunks)

        def handler(request):
            requests.append(request)
            return httpx.Response(status_code, headers={"content-type": "text/event-stream; charset=utf-8",
                                                        "location": "https://other.example.test/"}, stream=stream)

        def mock_client(**kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return original_client(**kwargs)

        monkeypatch.setattr(cloud_review.httpx, "Client", mock_client)
        return requests, stream

    return install


@pytest.mark.parametrize("provider", ["gemini", "openai", "qwen"])
def test_cloud_sends_only_sampled_evidence_with_explicit_ids(
        tmp_path, qwen_transport, provider):
    path, result = qwen_test_audio(tmp_path, 120)
    _, coverage = sample_clips(path)
    result["segments"] = [
        {"id": "S1", "start": 0, "end": 24, "rms_db": -20},
        {"id": "S2", "start": 24, "end": 32, "rms_db": -22},
        {"id": "S3", "start": 48, "end": 96, "rms_db": -18},
        {"id": "S4", "start": 0, "end": 120, "rms_db": -19}]
    original = json.dumps(result)
    body = review_body()
    body["moments"][0].update(dimension="旋律走向", concept="重复是相似音型再次出现；此处主奏短句反复出现。")
    expected_moments = body["moments"]
    raw = json.dumps(body)
    if provider == "qwen":
        wire = qwen_success_stream(body)
    elif provider == "gemini":
        wire = json.dumps({"candidates": [{"content": {"parts": [{"text": raw}]}}]}).encode()
    else:
        wire = json.dumps({"choices": [{"message": {"content": raw}}]}).encode()
    requests, stream = qwen_transport([wire])
    settings = ReviewRequest(provider=provider, api_key="sk-not-a-real-key", model="test-model",
                             base_url="https://qwen.example.test/custom/v1/", consent=True)
    review, actual_coverage = request_review(path, result, settings)
    assert len(requests) == 1 and stream.closed
    payload = json.loads(requests[0].content)
    if provider == "gemini":
        parts = payload["contents"][0]["parts"]
        assert payload["systemInstruction"]["parts"][0]["text"] == cloud_review.SYSTEM_PROMPT
    else:
        parts = payload["messages"][1]["content"]
        assert payload["messages"][0]["content"] == cloud_review.SYSTEM_PROMPT
    assert review["moments"] == expected_moments
    context = json.loads(parts[0]["text"].split("\n", 1)[1])
    assert context["allowed_evidence_ids"] == ["S1", "S3", "S4"]
    assert [segment["id"] for segment in context["segments"]] == context["allowed_evidence_ids"]
    assert context["segments"][0]["sampled_intervals"] == [coverage[0]]
    assert context["segments"][1]["sampled_intervals"] == [{"start": 48, "end": 56}, {"start": 64, "end": 88}]
    assert context["segments"][2]["sampled_intervals"] == coverage
    assert context["segments"][1]["end"] == 96
    assert context["segments"][1]["rms_db"] == -18
    assert json.dumps(result) == original
    assert actual_coverage == coverage
    for evidence_id in context["allowed_evidence_ids"]:
        body = review_body()
        body["dimensions"][0]["evidence_ids"] = [evidence_id]
        assert validate_review(json.dumps(body), result, coverage)
    assert review["summary"] == review_body()["summary"]


@pytest.mark.parametrize("base", [{}, {"base_url": ""}, {"base_url": "   "}, {"base_url": None}])
def test_qwen_requires_explicit_nonempty_base_url(base):
    with pytest.raises(ValidationError):
        ReviewRequest.model_validate({"provider": "qwen", "api_key": "sk-not-a-real-key",
                                      "model": "qwen3-omni-flash", "consent": True, **base})


@pytest.mark.parametrize("provider", ["gemini", "openai"])
def test_qwen_does_not_change_legacy_default_base_url(provider):
    settings = ReviewRequest(provider=provider, api_key="sk-not-a-real-key", model="test-model", consent=True)
    assert settings.base_url == "https://api.openai.com/v1"


@pytest.mark.parametrize("seconds,clip_count", [(3, 1), (32, 2), (60, 3), (97, 4)])
def test_qwen_single_audio_payload_preserves_pcm_and_original_mapping(
        tmp_path, demo_path, local_result, qwen_settings, qwen_transport, seconds, clip_count):
    path, result = (demo_path, local_result) if seconds == 32 else qwen_test_audio(tmp_path, seconds)
    clips, expected_coverage = sample_clips(path)
    body = review_body()
    if seconds == 3:
        body["moments"][0].update(start=1, end=2)
    elif seconds == 97:
        # This lies beyond the 96-second concatenated track, but inside the original song.
        body["moments"][0].update(start=96.2, end=96.8)
    requests, stream = qwen_transport([qwen_success_stream(body)])
    review, coverage = request_review(path, result, qwen_settings)

    assert len(requests) == 1
    assert stream.closed
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://qwen.example.test/custom/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-not-a-real-key"
    payload = json.loads(request.content)
    assert payload["model"] == qwen_settings.model
    assert payload["stream"] is True
    assert payload["modalities"] == ["text"]
    assert payload["stream_options"]["include_usage"] is True
    assert "sk-not-a-real-key" not in json.dumps(payload)
    content = next(message["content"] for message in payload["messages"] if message["role"] == "user")
    audio_parts = [part for part in content if part["type"] == "input_audio"]
    assert len(audio_parts) == 1
    data = audio_parts[0]["input_audio"]["data"]
    assert data.startswith("data:audio/wav;base64,")
    wav = base64.b64decode(data.split(",", 1)[1], validate=True)
    info = sf.info(io.BytesIO(wav))
    actual, sr = sf.read(io.BytesIO(wav), dtype="int16")
    assert info.format == "WAV" and info.subtype == "PCM_16"
    assert info.channels == 1 and sr == SAMPLE_RATE
    pcm_clips = [sf.read(io.BytesIO(base64.b64decode(clip["data"])), dtype="int16")[0] for clip in clips]
    assert len(pcm_clips) == clip_count
    np.testing.assert_array_equal(actual, np.concatenate(pcm_clips))
    assert len(actual) == sum(len(pcm) for pcm in pcm_clips)
    assert len(actual) / sr == pytest.approx(min(seconds, 96))
    if seconds == 97:
        # Exactly one second of unsampled source gaps must not be transmitted.
        assert sf.info(path).frames - len(actual) == SAMPLE_RATE
        assert any(left["end"] < right["start"] for left, right in zip(coverage, coverage[1:]))

    context_text = next(part["text"] for part in content
                        if part["type"] == "text" and '"audio_mapping"' in part["text"])
    context, _ = json.JSONDecoder().raw_decode(context_text[context_text.index("{"):])
    assert coverage == expected_coverage == sampling_plan(round(seconds * SAMPLE_RATE), SAMPLE_RATE)
    assert context["coverage"] == coverage
    mapping = context["audio_mapping"]
    assert len(mapping) == clip_count
    audio_frames = 0
    for entry, interval, pcm in zip(mapping, expected_coverage, pcm_clips):
        assert entry["start"] == interval["start"]
        assert entry["end"] == interval["end"]
        assert entry["audio_start"] == pytest.approx(audio_frames / sr, abs=0.001)
        audio_frames += len(pcm)
        assert entry["audio_end"] == pytest.approx(audio_frames / sr, abs=0.001)
    assert review["moments"] == [{**moment, "dimension": "", "concept": ""} for moment in body["moments"]]
    assert review["provider"] == "qwen" and review["model"] == qwen_settings.model


@pytest.mark.parametrize("done", [True, False], ids=["stop-and-DONE", "stop-and-usage-without-DONE"])
def test_qwen_sse_handles_split_utf8_and_ignores_reasoning_usage_and_other_choices(
        demo_path, local_result, qwen_settings, qwen_transport, done):
    raw = json.dumps(review_body(), ensure_ascii=False)
    midpoint = len(raw) // 2
    wire = b": keep-alive\r\n\r\n" + qwen_delta(role="assistant")
    wire += qwen_delta(reasoning_content="private-service-details sk-not-a-real-key")
    wire += qwen_event({"choices": [
        {"index": 0, "delta": {"content": raw[:midpoint], "reasoning_content": "not final text"},
         "finish_reason": None},
        {"index": 1, "delta": {"content": "not JSON sk-not-a-real-key"}, "finish_reason": "length"}]})
    wire += qwen_delta(raw[midpoint:]) + qwen_delta(finish_reason="stop")
    wire += qwen_event({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 50}})
    if done:
        wire += b"data: [DONE]\r\n\r\n"
    # Every multibyte character, CRLF and SSE event delimiter crosses transport boundaries.
    requests, stream = qwen_transport([wire[index:index + 1] for index in range(len(wire))])
    review, coverage = request_review(demo_path, local_result, qwen_settings)
    assert len(requests) == 1 and stream.closed
    assert coverage == local_result["sampling_plan"]
    assert review["summary"] == review_body()["summary"]
    assert review["dimensions"] == review_body()["dimensions"]
    assert "private-service-details" not in json.dumps(review)
    assert "sk-not-a-real-key" not in json.dumps(review)


def qwen_invalid_wire(case):
    raw = json.dumps(review_body(), ensure_ascii=False)
    text = qwen_delta(raw)
    stop = qwen_delta(finish_reason="stop")
    if case == "content-after-stop":
        return text + stop + qwen_delta("extra")
    if case == "data-after-DONE":
        return text + stop + b"data: [DONE]\n\n" + qwen_delta("extra")
    if case == "invalid-utf8":
        return b"data: \xff\n\n"
    if case == "multiline-event":
        return b'data: {"choices":\ndata: false}\n\n'
    if case == "complete-json-without-stop":
        return text
    if case == "DONE-without-stop":
        return text + b"data: [DONE]\n\n"
    if case in {"length", "content_filter", "tool_calls"}:
        return text + qwen_delta(finish_reason=case) + b"data: [DONE]\n\n"
    if case == "truncated-event":
        return text + b'data: {"choices": [{"delta": '
    if case == "malformed-json":
        return b"data: private-service-details sk-not-a-real-key\n\n" + text + stop
    if case == "non-object-event":
        return qwen_event(["private-service-details", "sk-not-a-real-key"]) + text + stop
    if case == "bad-choices":
        return qwen_event({"choices": {"delta": {"content": raw}}}) + text + stop
    if case == "non-string-content":
        return qwen_delta({"private-service-details": "sk-not-a-real-key"}) + text + stop
    if case == "stream-error":
        return text + qwen_event({"error": {"message": "private-service-details sk-not-a-real-key"}}) + stop
    if case == "no-final-text":
        return qwen_delta(role="assistant") + stop
    if case == "reasoning-only":
        return qwen_delta(reasoning_content=raw) + stop
    if case == "usage-only":
        return qwen_event({"choices": [], "usage": {"completion_tokens": 100}})
    if case == "invalid-review-json":
        return qwen_delta("private-service-details sk-not-a-real-key") + stop
    if case == "non-streaming-response":
        return json.dumps({"choices": [{"message": {"content": raw}}]}).encode()
    if case == "response-over-2MiB":
        return b":" + b"x" * (2 * 1024 * 1024) + b"\n\n" + text + stop
    if case == "text-over-50000":
        return qwen_delta(raw.ljust(50001)) + stop
    raise AssertionError(f"Unknown test case: {case}")


@pytest.mark.parametrize("case", [
    "complete-json-without-stop", "DONE-without-stop", "length", "content_filter", "tool_calls",
    "truncated-event", "malformed-json", "non-object-event", "bad-choices", "non-string-content",
    "stream-error", "no-final-text", "reasoning-only", "usage-only", "invalid-review-json",
    "non-streaming-response", "response-over-2MiB", "text-over-50000",
    "content-after-stop", "data-after-DONE", "invalid-utf8", "multiline-event",
])
def test_qwen_rejects_invalid_or_incomplete_sse_without_retry(
        demo_path, local_result, qwen_settings, qwen_transport, case):
    wire = qwen_invalid_wire(case)
    requests, stream = qwen_transport([wire[index:index + 8192] for index in range(0, len(wire), 8192)])
    with pytest.raises(ValueError) as error:
        request_review(demo_path, local_result, qwen_settings)
    assert len(requests) == 1 and stream.closed
    assert "private-service-details" not in str(error.value)
    assert "sk-not-a-real-key" not in str(error.value)


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_qwen_unicode_separators_in_json_are_not_sse_delimiters(
        demo_path, local_result, qwen_settings, qwen_transport, separator):
    body = review_body()
    body["summary"] = "前句" + separator + "后句"
    qwen_transport([qwen_success_stream(body)])
    review, _ = request_review(demo_path, local_result, qwen_settings)
    assert review["summary"] == body["summary"]


def test_qwen_multiline_sse_data(demo_path, local_result, qwen_settings, qwen_transport):
    raw = json.dumps(review_body(), ensure_ascii=False)
    wire = qwen_delta(raw).replace(b'"choices": ', b'"choices":\r\ndata: ', 1)
    qwen_transport([wire, qwen_delta(finish_reason="stop")])
    review, _ = request_review(demo_path, local_result, qwen_settings)
    assert review["summary"] == review_body()["summary"]


def test_qwen_38_requests_json_without_reasoning(demo_path, local_result, qwen_settings, qwen_transport):
    settings = qwen_settings.model_copy(update={"model": "qwen3.8-omni-flash"})
    requests, _ = qwen_transport([qwen_success_stream()])
    request_review(demo_path, local_result, settings)
    payload = json.loads(requests[0].content)
    assert payload["reasoning_effort"] == "none"
    assert payload["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("case", ["missing-style", "missing-melody"])
def test_qwen_requires_focused_dimensions(demo_path, local_result, qwen_settings, qwen_transport, case):
    body = review_body()
    body["dimensions"][0 if case == "missing-style" else 2]["name"] = "节奏"
    requests, _ = qwen_transport([qwen_success_stream(body)])
    with pytest.raises(ValueError, match="缺少曲风或旋律"):
        request_review(demo_path, local_result, qwen_settings)
    assert len(requests) == 1


def test_qwen_accepts_moment_across_contiguous_demo_boundary(
        demo_path, local_result, qwen_settings, qwen_transport):
    body = review_body()
    body["moments"][0].update(start=15, end=17)
    requests, _ = qwen_transport([qwen_success_stream(body)])
    review, _ = request_review(demo_path, local_result, qwen_settings)
    assert len(requests) == 1
    assert review["moments"][0]["start"] == 15
    assert review["moments"][0]["end"] == 17


def test_qwen_doubled_endpoint_is_rejected_before_sending(demo_path, local_result, qwen_settings, qwen_transport):
    settings = qwen_settings.model_copy(update={"base_url": "https://qwen.example.test/v1/chat/completions/"})
    requests, _ = qwen_transport([qwen_success_stream()])
    with pytest.raises(ValueError, match="Base URL"):
        request_review(demo_path, local_result, settings)
    assert requests == []


def test_qwen_accepts_text_at_50000_character_boundary(demo_path, local_result, qwen_settings, qwen_transport):
    raw = json.dumps(review_body(), ensure_ascii=False).ljust(50000)
    requests, _ = qwen_transport([qwen_delta(raw), qwen_delta(finish_reason="stop")])
    review, _ = request_review(demo_path, local_result, qwen_settings)
    assert review["summary"] == review_body()["summary"]
    assert len(requests) == 1


def test_qwen_rejects_original_song_gap_instead_of_remapping_it(tmp_path, qwen_settings, qwen_transport):
    path, result = qwen_test_audio(tmp_path, 97)
    body = review_body()
    # Concatenated time 24.05 is audible, but original-song time 24.05 falls in a sampling gap.
    body["moments"][0].update(start=24.05, end=24.2)
    requests, _ = qwen_transport([qwen_success_stream(body)])
    with pytest.raises(ValueError, match="采样范围"):
        request_review(path, result, qwen_settings)
    assert len(requests) == 1


@pytest.mark.parametrize("status_code", [302, 307, 400, 401, 403, 404, 413, 429, 500])
def test_qwen_http_errors_are_private_and_never_retried(
        demo_path, local_result, qwen_settings, qwen_transport, status_code):
    requests, stream = qwen_transport([b"private-service-details sk-not-a-real-key"], status_code=status_code)
    with pytest.raises(ValueError) as error:
        request_review(demo_path, local_result, qwen_settings)
    assert len(requests) == 1 and stream.closed
    assert "private-service-details" not in str(error.value)
    assert "sk-not-a-real-key" not in str(error.value)


@pytest.mark.parametrize("error_type", [httpx.ReadTimeout, httpx.ReadError])
def test_qwen_interrupted_stream_is_private_and_never_retried(
        demo_path, local_result, qwen_settings, qwen_transport, error_type):
    requests, stream = qwen_transport([qwen_delta(json.dumps(review_body(), ensure_ascii=False)),
                                       error_type("private-service-details sk-not-a-real-key")])
    with pytest.raises(ValueError) as error:
        request_review(demo_path, local_result, qwen_settings)
    assert len(requests) == 1 and stream.closed
    assert "private-service-details" not in str(error.value)
    assert "sk-not-a-real-key" not in str(error.value)


@pytest.mark.parametrize("escaped", [False, True], ids=["plain-key", "json-escaped-key"])
@pytest.mark.parametrize("field", ["summary", "concept"])
def test_qwen_final_text_echoing_credentials_is_rejected(
        demo_path, local_result, qwen_settings, qwen_transport, escaped, field):
    body = review_body()
    target = body if field == "summary" else body["moments"][0]
    target[field] = "sk-not-a-real-key"
    raw = json.dumps(body, ensure_ascii=False)
    if escaped:
        raw = raw.replace("sk-not-a-real-key", "\\u0073k-not-a-real-key")
    requests, _ = qwen_transport([qwen_delta(raw), qwen_delta(finish_reason="stop")])
    with pytest.raises(ValueError, match="敏感凭据") as error:
        request_review(demo_path, local_result, qwen_settings)
    assert len(requests) == 1
    assert "sk-not-a-real-key" not in str(error.value)


@pytest.mark.parametrize("case", ["http-error", "stream-error", "complete-json-without-stop", "credentials"])
def test_qwen_failed_run_cloud_preserves_previous_review_and_local_evidence(
        tmp_path, demo_path, local_result, qwen_settings, qwen_transport, case):
    (tmp_path / "audio.wav").write_bytes(demo_path.read_bytes())
    previous = json.loads(json.dumps(local_result))
    previous["review"] = {**review_body(), "provider": "gemini", "model": "previous-model"}
    previous["coverage"] = [{"start": 0, "end": 16}]
    snapshot = json.loads(json.dumps(previous))
    if case == "credentials":
        body = review_body()
        body["summary"] = "sk-not-a-real-key"
        wire, status_code = qwen_success_stream(body), 200
    elif case == "http-error":
        wire, status_code = b"private-service-details sk-not-a-real-key", 401
    else:
        wire, status_code = qwen_invalid_wire(case), 200
    with TestClient(server.app, base_url="http://127.0.0.1"):
        requests, stream = qwen_transport([wire], status_code=status_code)
        job = server.Job("qwen-failed-review", tmp_path, "demo.wav", status="reviewing",
                         result=previous, review_revision=2, finished=time.monotonic() - 60)
        started = time.monotonic()
        server.run_cloud(job, qwen_settings)
        assert len(requests) == 1 and stream.closed
        assert job.status == "ready" and job.progress == 100
        assert job.finished >= started
        assert job.result == snapshot
        assert job.review_revision == 2
        assert job.review_error
        public = json.dumps(job.public(), ensure_ascii=False)
        assert "private-service-details" not in public
        assert "sk-not-a-real-key" not in public



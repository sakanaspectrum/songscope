import hashlib
import html
import json
from pathlib import Path
from types import SimpleNamespace

import librosa
import numpy as np
import pytest

from songscope import music_tags as tags


def tone(seconds, frequency=440.0):
    time = np.arange(round(seconds * tags.INPUT_SAMPLE_RATE)) / tags.INPUT_SAMPLE_RATE
    return (0.15 * np.sin(2 * np.pi * frequency * time)).astype(np.float32)


class FakeSession:
    def __init__(self, output_factory=None):
        self.batch_sizes = []
        self.output_factory = output_factory
        self.inputs = [SimpleNamespace(
            name="melspectrogram", type="tensor(float)", shape=["batch_size", 128, 96]
        )]
        self.outputs = [
            SimpleNamespace(name="activations", type="tensor(float)", shape=["batch_size", 400]),
            SimpleNamespace(name="embeddings", type="tensor(float)", shape=["batch_size", 1280]),
        ]

    def get_inputs(self):
        return self.inputs

    def get_outputs(self):
        return self.outputs

    def run(self, names, feed):
        assert names == ["activations", "embeddings"]
        assert set(feed) == {"melspectrogram"}
        patches = feed["melspectrogram"]
        assert patches.dtype == np.float32
        assert patches.shape[1:] == (128, 96)
        assert np.isfinite(patches).all()
        batch = len(patches)
        self.batch_sizes.append(batch)
        if self.output_factory:
            return self.output_factory(batch)
        scores = np.broadcast_to(np.linspace(0.001, 0.005, 400, dtype=np.float32), (batch, 400)).copy()
        return [scores, np.zeros((batch, 1280), dtype=np.float32)]


@pytest.fixture
def fake_model(monkeypatch):
    session = FakeSession()
    labels = tuple(f"Class / {index}" for index in range(400))
    monkeypatch.setattr(tags, "_load_model", lambda: (session, labels))
    return session


@pytest.fixture(scope="module")
def real_model():
    # Deliberately require the supplied model and runtime; do not silently skip.
    return tags._load_model()


def assert_contract(result):
    assert set(result) == {"status", "model", "source", "license", "message", "labels", "segments", "limitations"}
    assert result["status"] in {"ready", "unavailable"}
    assert result["model"] == "EffnetDiscogs / Discogs400（实验性）"
    assert result["source"] == tags.MODEL_SOURCE
    assert result["license"] == "CC BY-NC-SA 4.0（非商用；商用需另行授权）"
    assert result["message"]
    for labels in [result["labels"], *(segment["labels"] for segment in result["segments"])]:
        assert all(set(item) == {"label", "score"} for item in labels)
        assert all(isinstance(item["label"], str) and 0 <= item["score"] <= 1 for item in labels)
        assert [item["score"] for item in labels] == sorted((item["score"] for item in labels), reverse=True)
    limitations = " ".join(result["limitations"])
    for required in ["Discogs400", "乐器/和弦", "不是校准概率", "绝对真值", "短片段", "训练域偏差",
                     "22050", "16 kHz", "Essentia", "逐数值回归", "标签映射未逐类独立验证"]:
        assert required in limitations
    json.dumps(result, ensure_ascii=False, allow_nan=False)


def test_real_model_hashes_metadata_cache_and_label_order(real_model):
    session, labels = real_model
    assert hashlib.sha256(tags.MODEL_PATH.read_bytes()).hexdigest() == tags.MODEL_SHA256
    assert hashlib.sha256(tags.LABELS_PATH.read_bytes()).hexdigest() == tags.LABELS_SHA256
    assert tags._load_model()[0] is session
    assert tags._load_model.cache_info().maxsize == 1
    tags._validate_session(session)
    assert session.get_providers() == ["CPUExecutionProvider"]
    options = session.get_session_options()
    assert options.intra_op_num_threads == 2
    assert options.inter_op_num_threads == 1
    raw = json.loads(tags.LABELS_PATH.read_text(encoding="utf-8"))
    assert len(labels) == 400
    assert labels == tuple(html.unescape(label).replace("---", " / ") for label in raw)
    assert labels[0] == "Blues / Boogie Woogie"


def test_real_model_finite_and_input_dependent(real_model):
    session, _ = real_model
    time = np.arange(3 * 16000) / 16000
    tonal = (0.15 * np.sin(2 * np.pi * 440 * time)).astype(np.float32)
    noise = np.random.default_rng(42).normal(0, 0.1, len(time)).astype(np.float32)
    patches = np.concatenate([tags._make_patches(signal, [0]) for signal in (tonal, noise)])
    activations, embeddings = session.run(["activations", "embeddings"], {"melspectrogram": patches})
    assert activations.shape == (2, 400)
    assert embeddings.shape == (2, 1280)
    assert activations.dtype == embeddings.dtype == np.float32
    assert np.isfinite(activations).all() and np.isfinite(embeddings).all()
    assert np.all((activations >= 0) & (activations <= 1))
    assert not np.allclose(activations[0], activations[1], atol=1e-5, rtol=1e-4)
    assert not np.allclose(embeddings[0], embeddings[1], atol=1e-5, rtol=1e-4)


def test_real_analysis_has_scores_and_no_silent_patch_labels(real_model):
    audio = tone(8.123)
    audio[3 * 22050:] = 0
    original = audio.copy()
    result = tags.analyze_tags(audio, 22050)
    assert_contract(result)
    assert result["status"] == "ready"
    assert len(result["labels"]) == 5
    assert len(result["segments"]) == 7
    assert [len(segment["labels"]) for segment in result["segments"]] == [3, 3, 3, 3, 0, 0, 0]
    assert result["segments"][0]["start"] == 0
    assert result["segments"][-1]["end"] == 8.0 < len(audio) / 22050
    assert np.array_equal(audio, original)


@pytest.mark.parametrize("level", [0.0, 1e-5])
def test_silence_returns_unavailable_without_inference(monkeypatch, real_model, level):
    def forbidden(*args):
        pytest.fail("Silent patches must not be sent to inference")
    monkeypatch.setattr(tags, "_run_batch", forbidden)
    audio = np.full(3 * 22050, level, dtype=np.float32)
    result = tags.analyze_tags(audio, 22050)
    assert_contract(result)
    assert result["status"] == "unavailable"
    assert result["labels"] == []
    assert result["segments"] and all(not segment["labels"] for segment in result["segments"])
    assert "静音门限" in result["message"]


@pytest.mark.parametrize("sample_count", [127 * 256, (16 * 62 + 127) * 256 + 51])
def test_bounded_preprocessing_matches_global_centered_stft(sample_count):
    signal = np.random.default_rng(7).normal(0, 0.1, sample_count).astype(np.float32)
    global_spectrum = librosa.stft(
        signal, n_fft=512, hop_length=256, win_length=512,
        window=np.hanning(512), center=True, pad_mode="constant",
    )
    mel_filter = librosa.filters.mel(
        sr=16000, n_fft=512, n_mels=96, fmin=0, fmax=8000, htk=False, norm="slaney"
    )
    expected = np.log10(1 + 10000 * (mel_filter @ np.abs(global_spectrum) ** 2)).T
    # Also check the first centered frame with an explicit, unnormalized rFFT.
    first_frame = np.pad(signal, (256, 256))[:512] * np.hanning(512)
    manual_power = np.abs(np.fft.rfft(first_frame)) ** 2
    manual_mel = np.log10(1 + 10000 * (mel_filter @ manual_power))
    np.testing.assert_allclose(expected[0], manual_mel, rtol=2e-5, atol=2e-5)
    offsets = tags._patch_offsets(sample_count)
    for start in range(0, len(offsets), 16):
        selected = offsets[start:start + 16]
        actual = tags._make_patches(signal, selected)
        assert actual.dtype == np.float32
        assert actual.flags.c_contiguous
        assert actual.shape == (len(selected), 128, 96)
        for index, offset in enumerate(selected):
            np.testing.assert_allclose(actual[index], expected[offset:offset + 128], rtol=2e-5, atol=2e-5)


@pytest.mark.parametrize("seconds", [0.1, 2.031, 2.032, 3, 8.123, 20.3])
def test_exact_patch_coverage_and_discarded_tail(fake_model, seconds):
    audio = tone(seconds)
    result = tags.analyze_tags(audio, 22050)
    assert_contract(result)
    duration = len(audio) / 22050
    samples_16k = (len(audio) * 16000 + 22049) // 22050
    offsets = range(0, max(0, 1 + samples_16k // 256 - 128 + 1), 62)
    assert len(result["segments"]) == len(offsets)
    assert result["status"] == ("ready" if offsets else "unavailable")
    for segment, offset in zip(result["segments"], offsets):
        assert segment["start"] == max(0, (offset * 256 - 256) / 16000)
        assert segment["end"] == min(duration, (offset + 128) * 256 / 16000)
        assert 0 <= segment["start"] < segment["end"] <= duration
        assert len(segment["labels"]) == 3
    assert all(1 <= size <= 16 for size in fake_model.batch_sizes)
    if seconds == 3:
        assert result["segments"][-1]["end"] == 2.048


def test_silence_is_excluded_from_aggregation_and_low_scores_are_retained(fake_model):
    def output(batch):
        scores = np.zeros((batch, 400), dtype=np.float32)
        scores[:, 0] = np.arange(1, batch + 1) * 0.01
        scores[:, 1] = 0.005
        return [scores, np.zeros((batch, 1280), dtype=np.float32)]
    fake_model.output_factory = output
    audio = tone(8)
    audio[3 * 22050:] = 0
    result = tags.analyze_tags(audio, 22050)
    assert fake_model.batch_sizes == [4]  # Not seven: three entirely silent patches.
    assert result["labels"][0] == {"label": "Class / 0", "score": pytest.approx(0.025)}
    assert result["labels"][1]["score"] == pytest.approx(0.005)
    assert len(result["labels"]) == 5  # Preserve even zero/low candidates, not a hard genre decision.
    assert "低分不硬判曲风" in result["message"]
    assert [len(segment["labels"]) for segment in result["segments"]] == [3, 3, 3, 3, 0, 0, 0]


def test_ten_minute_input_uses_bounded_fft_blocks_and_batches(monkeypatch, real_model):
    original_stft = tags.librosa.stft
    original_run_batch = tags._run_batch
    block_lengths, batch_sizes = [], []
    def checked_stft(block, **kwargs):
        block_lengths.append(len(block))
        assert len(block) <= ((16 - 1) * 62 + 128 - 1) * 256 + 512
        return original_stft(block, **kwargs)
    def checked_run_batch(session, patches):
        assert session is real_model[0]
        batch_sizes.append(len(patches))
        return original_run_batch(session, patches)
    monkeypatch.setattr(tags.librosa, "stft", checked_stft)
    monkeypatch.setattr(tags, "_run_batch", checked_run_batch)
    # A full ten-minute real CPU inference, including the final partial batch.
    audio = tone(600)
    result = tags.analyze_tags(audio, 22050)
    assert result["status"] == "ready"
    assert len(result["segments"]) == 603
    assert len(block_lengths) == 38
    assert batch_sizes == [16] * 37 + [11]
    assert result["segments"][-1]["end"] == 599.232
    assert_contract(result)


@pytest.mark.parametrize("attribute", ["MODEL_PATH", "LABELS_PATH"])
def test_missing_file_is_unavailable_not_an_exception(monkeypatch, attribute):
    target = getattr(tags, attribute)
    original_read = Path.read_bytes
    def missing(path):
        if path == target:
            raise FileNotFoundError(str(path))
        return original_read(path)
    monkeypatch.setattr(Path, "read_bytes", missing)
    monkeypatch.setattr(tags, "_load_model", tags._load_model.__wrapped__)
    result = tags.analyze_tags(tone(3), 22050)
    assert_contract(result)
    assert result["status"] == "unavailable"
    assert target.name in result["message"]
    assert "不会自动联网下载" in result["message"]
    assert result["labels"] == result["segments"] == []


def test_missing_onnxruntime_is_unavailable(monkeypatch):
    original_import = tags.importlib.import_module
    def missing(name, *args, **kwargs):
        if name == "onnxruntime":
            raise ModuleNotFoundError("No module named onnxruntime", name="onnxruntime")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(tags.importlib, "import_module", missing)
    monkeypatch.setattr(tags, "_load_model", tags._load_model.__wrapped__)
    result = tags.analyze_tags(tone(3), 22050)
    assert_contract(result)
    assert result["status"] == "unavailable"
    assert "未安装可选依赖 onnxruntime" in result["message"]


@pytest.mark.parametrize("attribute", ["MODEL_PATH", "LABELS_PATH"])
def test_hash_mismatch_propagates(monkeypatch, attribute):
    target = getattr(tags, attribute)
    original_read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: b"corrupt" if path == target else original_read(path))
    monkeypatch.setattr(tags, "_load_model", tags._load_model.__wrapped__)
    with pytest.raises(ValueError, match="SHA-256"):
        tags.analyze_tags(tone(3), 22050)


@pytest.mark.parametrize("raw_labels", [["only one"], [None] * 400, [""] * 400, {"labels": ["a"] * 400}])
def test_malformed_label_array_propagates(monkeypatch, raw_labels):
    data = json.dumps(raw_labels).encode("utf-8")
    original_read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: data if path == tags.LABELS_PATH else original_read(path))
    monkeypatch.setattr(tags, "LABELS_SHA256", hashlib.sha256(data).hexdigest())
    with pytest.raises(ValueError, match="400"):
        tags._load_model.__wrapped__()


def test_unexpected_loader_and_inference_errors_propagate(monkeypatch, fake_model):
    def broken(*args, **kwargs):
        raise RuntimeError("unexpected failure")
    fake_model.run = broken
    with pytest.raises(RuntimeError, match="unexpected failure"):
        tags.analyze_tags(tone(3), 22050)
    monkeypatch.setattr(tags, "_load_model", broken)
    with pytest.raises(RuntimeError, match="unexpected failure"):
        tags.analyze_tags(tone(3), 22050)


@pytest.mark.parametrize("case", ["empty", "stereo", "nan", "infinity", "complex", "strings", "too_long", "float32_overflow"])
def test_invalid_audio_rejected(case):
    audio = {
        "empty": np.empty(0), "stereo": np.zeros((10, 2)), "nan": [np.nan],
        "infinity": [np.inf], "complex": [1 + 1j], "strings": ["audio"],
        "float32_overflow": [1e300],
    }.get(case)
    if case == "too_long":
        audio = np.zeros(600 * 22050 + 1, dtype=np.float32)
    with pytest.raises((ValueError, FloatingPointError)):
        tags.analyze_tags(audio, 22050)


@pytest.mark.parametrize("sample_rate", [16000, 0, True, None, "22050", np.nan, np.inf])
def test_invalid_sample_rate_rejected(sample_rate):
    with pytest.raises(ValueError, match="22050"):
        tags.analyze_tags(np.zeros(10, dtype=np.float32), sample_rate)


@pytest.mark.parametrize("node,attribute,value", [
    ("input", "name", "wrong"), ("input", "shape", [1, 128, 96]),
    ("input", "shape", ["batch", 128, 95]), ("input", "type", "tensor(double)"),
    ("activations", "shape", ["batch", 399]), ("embeddings", "shape", ["batch", 1281]),
    ("embeddings", "name", "wrong"),
])
def test_wrong_session_metadata_rejected(node, attribute, value):
    session = FakeSession()
    selected = session.inputs[0] if node == "input" else next(x for x in session.outputs if x.name == node)
    setattr(selected, attribute, value)
    with pytest.raises(ValueError):
        tags._validate_session(session)


@pytest.mark.parametrize("case", ["activation_shape", "embedding_shape", "nan", "infinity", "above_one", "negative", "dtype", "count"])
def test_invalid_inference_outputs_rejected(case):
    def output(batch):
        activations = np.zeros((batch, 400), dtype=np.float32)
        embeddings = np.zeros((batch, 1280), dtype=np.float32)
        if case == "activation_shape":
            activations = activations[:, :399]
        elif case == "embedding_shape":
            embeddings = embeddings[:, :1279]
        elif case == "nan":
            activations[0, 0] = np.nan
        elif case == "infinity":
            embeddings[0, 0] = np.inf
        elif case == "above_one":
            activations[0, 0] = 1.0001
        elif case == "negative":
            activations[0, 0] = -0.0001
        elif case == "dtype":
            activations = activations.astype(np.float64)
        elif case == "count":
            return [activations]
        return [activations, embeddings]
    with pytest.raises(ValueError):
        tags._run_batch(FakeSession(output), np.zeros((1, 128, 96), dtype=np.float32))


@pytest.mark.parametrize("case", ["empty", "too_large", "dimensions", "dtype", "nan"])
def test_invalid_inference_input_rejected(case):
    batch = 0 if case == "empty" else 17 if case == "too_large" else 1
    patches = np.zeros((batch, 128, 96), dtype=np.float32)
    if case == "dimensions":
        patches = patches.transpose(0, 2, 1)
    elif case == "dtype":
        patches = patches.astype(np.float64)
    elif case == "nan":
        patches[0, 0, 0] = np.nan
    session = FakeSession()
    with pytest.raises(ValueError):
        tags._run_batch(session, patches)
    assert session.batch_sizes == []


def test_tied_top_labels_preserve_class_order():
    scores = np.zeros(400, dtype=np.float32)
    labels = tuple(f"Class {index}" for index in range(400))
    assert [item["label"] for item in tags._top_labels(scores, labels, 5)] == list(labels[:5])

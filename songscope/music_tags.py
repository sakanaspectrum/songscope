"""Local, experimental Discogs400 tagging; no downloads or categorical decisions."""
from __future__ import annotations

import hashlib
import html
import importlib
import json
from functools import lru_cache
from pathlib import Path
from threading import Lock

import librosa
import numpy as np

MODEL_NAME = "EffnetDiscogs / Discogs400（实验性）"
MODEL_SOURCE = (
    "https://raw.githubusercontent.com/MTG/essentia-models/"
    "c298db07de13e79d9b1ab892b074ccad4cc10c20/effnetdiscogs/"
    "effnetdiscogs-bsdynamic-1.onnx"
)
MODEL_LICENSE = "CC BY-NC-SA 4.0（非商用；商用需另行授权）"
_MODEL_DIR = Path(__file__).resolve().parents[1] / "models"
MODEL_PATH = _MODEL_DIR / "effnetdiscogs-bsdynamic-1.onnx"
LABELS_PATH = _MODEL_DIR / "discogs400-labels.json"
MODEL_SHA256 = "a280825b334797cf677939db8cd5762c0392aedd0ca6415dbc1cd083f045e43c"
LABELS_SHA256 = "de95fa45a241565916f2160749ce32a08a11529c78d88bff62f68732678ef629"
INPUT_SAMPLE_RATE = 22050
MODEL_SAMPLE_RATE = 16000
MAX_SECONDS = 600
FFT_SIZE = 512
FRAME_HOP = 256
MEL_BANDS = 96
PATCH_FRAMES = 128
PATCH_HOP = 62
MAX_BATCH_SIZE = 16
SILENCE_RMS = 1e-3  # -60 dBFS, assuming full scale = 1; never normalize quiet audio.
_MODEL_LOCK = Lock()

LIMITATIONS = (
    "只有 Discogs400 曲风标签，不是乐器/和弦识别，也不提供专业乐评结论。",
    "激活值不是校准概率，没有绝对真值；低分或相近分数不能硬判曲风。",
    "短片段与训练域偏差会影响结果，合成音频、非音乐和混合曲风尤其不可靠。",
    "输入是音频 22050 Hz 代理再转 16 kHz，不等同于直接分析原始音源。",
    "本地前处理移植尚未与 Essentia 原实现逐数值回归；官方演示标签映射未逐类独立验证。",
    "仅分析完整的 128 帧 patch（步长 62 帧），丢弃残缺尾部；标注范围不代表覆盖全部音频。",
    "静音门限为 16 kHz 波形 patch RMS > -60 dBFS；更低电平也会被忽略，静音 patch 不输出标签。",
    "整体分数是非静音 patch 激活值的等权平均；patch 彼此重叠，不是独立证据或时长加权概率。",
)


class _UnavailableError(Exception):
    """Expected absence of optional local resources, not inference failure."""


def _result(status: str, message: str, labels=None, segments=None) -> dict:
    return {
        "status": status,
        "model": MODEL_NAME,
        "source": MODEL_SOURCE,
        "license": MODEL_LICENSE,
        "message": message,
        "labels": [] if labels is None else labels,
        "segments": [] if segments is None else segments,
        "limitations": list(LIMITATIONS),
    }


def _read_verified(path: Path, expected_hash: str) -> bytes:
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        raise _UnavailableError(
            f"未启用曲风标签：缺少本地模型或标签文件 {path.name}；不会自动联网下载。"
        ) from exc
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise ValueError(f"曲风标签文件 SHA-256 校验失败：{path.name}")
    return data


def _validate_metadata(node, name: str, dimensions: tuple[int, ...]) -> None:
    shape = node.shape
    if (
        node.name != name
        or node.type != "tensor(float)"
        or not isinstance(shape, (list, tuple))
        or len(shape) != len(dimensions) + 1
        or not (shape[0] is None or isinstance(shape[0], str))
        or tuple(shape[1:]) != dimensions
    ):
        raise ValueError(f"ONNX 张量契约不匹配：{name}，实际 {node.type} {shape}")


def _validate_session(session) -> None:
    inputs, outputs = session.get_inputs(), session.get_outputs()
    if len(inputs) != 1 or len(outputs) != 2:
        raise ValueError("ONNX 输入/输出数量不匹配。")
    _validate_metadata(inputs[0], "melspectrogram", (PATCH_FRAMES, MEL_BANDS))
    by_name = {node.name: node for node in outputs}
    if set(by_name) != {"activations", "embeddings"}:
        raise ValueError("ONNX 输出名称不匹配。")
    _validate_metadata(by_name["activations"], "activations", (400,))
    _validate_metadata(by_name["embeddings"], "embeddings", (1280,))


@lru_cache(maxsize=1)
def _load_model():
    # Pass verified bytes to ORT so a changed file cannot bypass the hash check.
    model_bytes = _read_verified(MODEL_PATH, MODEL_SHA256)
    labels_bytes = _read_verified(LABELS_PATH, LABELS_SHA256)
    raw_labels = json.loads(labels_bytes.decode("utf-8"))
    if (
        not isinstance(raw_labels, list)
        or len(raw_labels) != 400
        or any(not isinstance(label, str) or not label.strip() for label in raw_labels)
    ):
        raise ValueError("Discogs400 标签必须为保持官方顺序的 400 项非空字符串数组。")
    labels = tuple(html.unescape(label).replace("---", " / ") for label in raw_labels)
    try:
        ort = importlib.import_module("onnxruntime")
    except ModuleNotFoundError as exc:
        if exc.name != "onnxruntime":
            raise
        raise _UnavailableError(
            "未启用曲风标签：未安装可选依赖 onnxruntime；不会自动安装或联网下载。"
        ) from exc
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    session = ort.InferenceSession(
        model_bytes, sess_options=options, providers=["CPUExecutionProvider"]
    )
    _validate_session(session)
    return session, labels


@lru_cache(maxsize=1)
def _mel_filter() -> np.ndarray:
    # Slaney frequency spacing, linear-Hz triangles, unit triangle area.
    return librosa.filters.mel(
        sr=MODEL_SAMPLE_RATE, n_fft=FFT_SIZE, n_mels=MEL_BANDS,
        fmin=0.0, fmax=8000.0, htk=False, norm="slaney", dtype=np.float32,
    )


def _patch_offsets(sample_count: int) -> range:
    # Exactly the frame count of center=True, constant-padding STFT.
    frame_count = 1 + sample_count // FRAME_HOP
    return range(0, max(0, frame_count - PATCH_FRAMES + 1), PATCH_HOP)


def _sample_bounds(offset: int, sample_count: int) -> tuple[int, int]:
    return max(0, offset * FRAME_HOP - FFT_SIZE // 2), min(
        sample_count, (offset + PATCH_FRAMES) * FRAME_HOP
    )


def _make_patches(signal: np.ndarray, offsets) -> np.ndarray:
    """Bounded STFT blocks, equivalent to global center=True/pad_mode='constant'."""
    first, last = offsets[0], offsets[-1]
    first_sample = first * FRAME_HOP - FFT_SIZE // 2
    last_sample = (last + PATCH_FRAMES) * FRAME_HOP
    block = signal[max(0, first_sample):min(len(signal), last_sample)]
    # Only pad at the original audio edges, never at an interior block boundary.
    block = np.pad(block, (max(0, -first_sample), max(0, last_sample - len(signal))),
                   mode="constant")
    spectrum = librosa.stft(
        block, n_fft=FFT_SIZE, hop_length=FRAME_HOP, win_length=FFT_SIZE,
        window=np.hanning(FFT_SIZE), center=False,
    )
    power = np.abs(spectrum)
    np.square(power, out=power)  # Unnormalized rFFT power, no one-sided doubling.
    mel = _mel_filter() @ power
    mel *= 10000.0
    mel += 1.0
    np.log10(mel, out=mel)
    # At most 16 patches, rather than materializing the full-track spectrogram.
    return np.ascontiguousarray(np.stack([
        mel[:, offset - first:offset - first + PATCH_FRAMES].T for offset in offsets
    ]), dtype=np.float32)


def _validate_tensor(value, shape: tuple[int, ...], name: str) -> None:
    if not isinstance(value, np.ndarray) or value.shape != shape or value.dtype != np.float32:
        raise ValueError(f"{name} 必须是 float32{shape}。")
    if not np.isfinite(value).all():
        raise ValueError(f"{name} 包含非有限数值。")


def _run_batch(session, patches: np.ndarray) -> np.ndarray:
    if not isinstance(patches, np.ndarray) or patches.ndim != 3:
        raise ValueError("melspectrogram 必须为三维张量。")
    batch_size = patches.shape[0]
    if not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError("ONNX batch 必须包含 1 至 16 个 patch。")
    _validate_tensor(patches, (batch_size, PATCH_FRAMES, MEL_BANDS), "melspectrogram")
    outputs = session.run(["activations", "embeddings"], {"melspectrogram": patches})
    if not isinstance(outputs, (list, tuple)) or len(outputs) != 2:
        raise ValueError("ONNX 推理输出数量不匹配。")
    activations, embeddings = outputs
    _validate_tensor(activations, (batch_size, 400), "activations")
    _validate_tensor(embeddings, (batch_size, 1280), "embeddings")
    if np.any(activations < 0.0) or np.any(activations > 1.0):
        raise ValueError("ONNX activations 超出 0..1 范围。")
    return activations


def _top_labels(scores: np.ndarray, labels: tuple[str, ...], count: int) -> list[dict]:
    # Stable ties retain the original class-index ordering, not alphabetical order.
    indices = np.argsort(-scores, kind="stable")[:count]
    return [{"label": labels[index], "score": float(scores[index])} for index in indices]


def _validate_audio(y, sr) -> np.ndarray:
    if (
        isinstance(sr, (bool, np.bool_))
        or not isinstance(sr, (int, float, np.integer, np.floating))
        or sr != INPUT_SAMPLE_RATE
    ):
        raise ValueError("曲风标签输入采样率必须为 22050 Hz。")
    audio = np.asarray(y)
    if audio.ndim != 1 or not 0 < audio.size <= MAX_SECONDS * INPUT_SAMPLE_RATE:
        raise ValueError("曲风标签输入必须为非空、最长 10 分钟的单声道音频。")
    if audio.dtype.kind not in "fiu" or not np.isfinite(audio).all():
        raise ValueError("曲风标签输入必须为有限实数音频。")
    with np.errstate(over="raise", invalid="raise"):
        return np.asarray(audio, dtype=np.float32)


def analyze_tags(y, sr) -> dict:
    """Return experimental activations; unexpected failures propagate."""
    audio = _validate_audio(y, sr)
    duration = len(audio) / INPUT_SAMPLE_RATE
    try:
        # lru_cache alone permits duplicate first loads on concurrent requests.
        with _MODEL_LOCK:
            session, labels = _load_model()
    except _UnavailableError as exc:
        return _result("unavailable", str(exc))

    signal = librosa.resample(
        audio, orig_sr=INPUT_SAMPLE_RATE, target_sr=MODEL_SAMPLE_RATE,
        res_type="soxr_hq", fix=True, scale=False,
    )
    expected_samples = (len(audio) * MODEL_SAMPLE_RATE + INPUT_SAMPLE_RATE - 1) // INPUT_SAMPLE_RATE
    _validate_tensor(signal, (expected_samples,), "16 kHz 音频")
    offsets = _patch_offsets(len(signal))
    if not offsets:
        return _result("unavailable", "音频过短，没有完整的 128 帧 patch；未补造残缺 patch 标签。")

    segments = []
    score_sum = np.zeros(400, dtype=np.float64)
    active_count = 0
    for batch_start in range(0, len(offsets), MAX_BATCH_SIZE):
        batch_offsets = offsets[batch_start:batch_start + MAX_BATCH_SIZE]
        active_indices, batch_segments = [], []
        for index, offset in enumerate(batch_offsets):
            start_sample, end_sample = _sample_bounds(offset, len(signal))
            clip = signal[start_sample:end_sample]
            rms = float(np.sqrt(np.mean(np.square(clip, dtype=np.float64))))
            if rms > SILENCE_RMS:
                active_indices.append(index)
            batch_segments.append({
                "start": max(0.0, (offset * FRAME_HOP - FFT_SIZE // 2) / MODEL_SAMPLE_RATE),
                "end": min(duration, (offset + PATCH_FRAMES) * FRAME_HOP / MODEL_SAMPLE_RATE),
                "labels": [],
            })
        if active_indices:
            patches = _make_patches(signal, batch_offsets)
            predictions = _run_batch(session, patches[active_indices])
            score_sum += predictions.sum(axis=0, dtype=np.float64)
            active_count += len(predictions)
            for index, scores in zip(active_indices, predictions):
                batch_segments[index]["labels"] = _top_labels(scores, labels, 3)
        segments.extend(batch_segments)

    if not active_count:
        return _result(
            "unavailable", "所有完整 patch 均低于或等于静音门限（RMS -60 dBFS），不输出曲风标签；残缺尾部未分析。",
            segments=segments,
        )
    return _result(
        "ready",
        f"仅展示 {active_count}/{len(offsets)} 个非静音完整 patch 的候选激活值："
        "整体 top5、每 patch top3；低分不硬判曲风，分数不是校准概率。残缺尾部不补标签。",
        labels=_top_labels(score_sum / active_count, labels, 5),
        segments=segments,
    )

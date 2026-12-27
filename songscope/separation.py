from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

LIMITATIONS = [
    "HPSS 按持续谐波与瞬态打击形态分离，不是人声/伴奏分离，也不对应独立真实乐器。",
    "人声、吉他等可能同时进入两路；结果可能有串音和处理伪影，仅用于辅助回听。",
    "两路保持分析混音的时间轴和增益，使用 22.05 kHz 单声道浮点 WAV，不代表原始母带。",
]


def separate_hpss(y: np.ndarray, sr: int, directory: Path) -> dict:
    hop = 512
    block = (30 * sr // hop) * hop
    context = ((sr + hop - 1) // hop) * hop
    harmonic_path, percussive_path = directory / "harmonic.wav", directory / "percussive.wav"
    with sf.SoundFile(harmonic_path, "w", samplerate=sr, channels=1, subtype="FLOAT") as harmonic_file, \
            sf.SoundFile(percussive_path, "w", samplerate=sr, channels=1, subtype="FLOAT") as percussive_file:
        for start in range(0, len(y), block):
            end = min(len(y), start + block)
            left, right = max(0, start - context), min(len(y), end + context)
            spectrum = librosa.stft(y[left:right], n_fft=2048, hop_length=hop)
            harmonic, percussive = librosa.decompose.hpss(spectrum, kernel_size=31, power=2, margin=1)
            crop = slice(start - left, end - left)
            harmonic_file.write(librosa.istft(harmonic, hop_length=hop, length=right - left)[crop])
            percussive_file.write(librosa.istft(percussive, hop_length=hop, length=right - left)[crop])
    return {
        "status": "ready", "method": "HPSS", "sample_rate": sr,
        "stems": [{"id": "harmonic", "label": "谐波成分"}, {"id": "percussive", "label": "打击成分"}],
        "limitations": list(LIMITATIONS),
    }

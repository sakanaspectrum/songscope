from __future__ import annotations

import io
import math
import subprocess
from pathlib import Path
from typing import Callable

import imageio_ffmpeg
import librosa
import numpy as np
import soundfile as sf
from scipy.ndimage import median_filter
from scipy.signal import find_peaks

from .music_tags import analyze_tags
from .sampling import sampling_plan
from .separation import LIMITATIONS as SEPARATION_LIMITATIONS, separate_hpss

MAX_UPLOAD = 64 * 1024 * 1024
ALLOWED_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac"}
SAMPLE_RATE = 22050
MAX_SECONDS = 600
NOTE_NAMES = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"]


def db(value: float) -> float:
    return round(float(20 * np.log10(max(float(value), 1e-7))), 2)


def decode_audio(source: Path, target: Path) -> tuple[np.ndarray, int]:
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-threads", "1",
        "-protocol_whitelist", "file,pipe", "-format_whitelist", "wav,mp3,flac,ogg,mov,aac",
        "-i", str(source), "-map", "0:a:0", "-vn",
        "-t", str(MAX_SECONDS + 1), "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-c:a", "pcm_s16le", "-y", str(target),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=120)
        y, sr = sf.read(target, dtype="float32")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as exc:
        raise ValueError("无法解码音频，请确认文件未损坏且包含音轨。") from exc
    duration = len(y) / sr
    if duration > MAX_SECONDS:
        raise ValueError("原型目前支持最长 10 分钟的音频，请先裁剪。")
    if duration < 3:
        raise ValueError("音频至少需要 3 秒，过短片段无法做有效分析。")
    if not np.isfinite(y).all() or np.max(np.abs(y)) < 1e-5:
        raise ValueError("音频为静音或无有效信号，请换一个文件。")
    return y, sr


def estimate_key(chroma: np.ndarray) -> tuple[str | None, str]:
    profile = chroma.mean(axis=1)
    if np.std(profile) < 0.015:
        return None, "音级分布不突出，未给出调性候选。"
    templates = (
        ("大调", np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])),
        ("小调", np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])),
    )
    candidates = []
    for mode, template in templates:
        for root in range(12):
            score = float(np.corrcoef(profile, np.roll(template, root))[0, 1])
            candidates.append((score, f"{NOTE_NAMES[root]} {mode}"))
    candidates.sort(reverse=True)
    best, second = candidates[:2]
    if best[0] < 0.45:
        return None, "音级模板匹配较弱，无法可靠推测调性。"
    note = f"音级分布模板候选，次选 {second[1]}；不是和弦识别，也不排除转调或调式音乐。"
    if best[0] - second[0] < 0.08:
        note = "候选差异很小，存在明显歧义。" + note
    return best[1], note


def analyze_audio(source: Path, normalized: Path, filename: str, progress: Callable) -> dict:
    progress("解码音频", 10)
    y, sr = decode_audio(source, normalized)
    duration = len(y) / sr
    progress("计算节奏、能量和音级分布（首次运行可能稍慢）", 25)
    analysis_sr, hop = 11025, 256
    signal = librosa.resample(y, orig_sr=sr, target_sr=analysis_sr)
    spectrum = np.abs(librosa.stft(signal, n_fft=2048, hop_length=hop))
    times = librosa.frames_to_time(np.arange(spectrum.shape[1]), sr=analysis_sr, hop_length=hop)
    rms = librosa.feature.rms(y=signal, frame_length=2048, hop_length=hop)[0]
    rms_db = 20 * np.log10(np.maximum(rms, 1e-7))
    centroid = librosa.feature.spectral_centroid(S=spectrum, sr=analysis_sr)[0]
    onset = librosa.onset.onset_strength(S=librosa.amplitude_to_db(spectrum, ref=np.max), sr=analysis_sr, hop_length=hop)
    onset_frames = librosa.onset.onset_detect(onset_envelope=onset, sr=analysis_sr, hop_length=hop)
    onset_times = librosa.frames_to_time(onset_frames, sr=analysis_sr, hop_length=hop)
    bpm = None
    bpm_note = "节拍跟踪估计，可能存在半速或倍速歧义；不是风格标签。"
    if duration >= 8 and len(onset_frames) >= 6 and np.max(onset) > 0.2:
        tempo, beats = librosa.beat.beat_track(onset_envelope=onset, sr=analysis_sr, hop_length=hop)
        if len(beats) >= 4:
            bpm = round(float(np.asarray(tempo).ravel()[0]), 1)
    if bpm is None:
        bpm_note = "未检测到足够稳定的节拍，暂不报告速度。"
    chroma = librosa.feature.chroma_stft(S=spectrum ** 2, sr=analysis_sr, hop_length=hop, n_fft=2048, tuning=0.0)
    key_candidate, key_note = estimate_key(chroma)
    progress("寻找变化点和主导音高轨迹", 55)
    pitches, magnitudes = librosa.piptrack(S=spectrum, sr=analysis_sr, n_fft=2048, hop_length=hop, fmin=130, fmax=1200, threshold=0.2)
    strongest = magnitudes.argmax(axis=0)
    columns = np.arange(len(strongest))
    dominant = pitches[strongest, columns]
    valid_pitch = (dominant > 0) & (rms_db > max(-65, float(np.max(rms_db)) - 35))
    midi = np.full(dominant.shape, np.nan, dtype=np.float64)
    midi[valid_pitch] = librosa.hz_to_midi(dominant[valid_pitch])
    boundaries = choose_boundaries(times, rms_db, chroma, centroid, duration)
    segments = []
    overall_rms_db = db(np.sqrt(np.mean(signal ** 2)))
    for index, (start, end) in enumerate(zip(boundaries[:-1], boundaries[1:]), 1):
        mask = (times >= start) & (times < end)
        energy = db(np.sqrt(np.mean(rms[mask] ** 2)))
        brightness = round(float(np.mean(centroid[mask])), 1)
        density = float(np.sum((onset_times >= start) & (onset_times < end)) / (end - start))
        section_pitch = midi[mask & np.isfinite(midi)]
        section_times = times[mask & np.isfinite(midi)]
        pitch = round(float(np.median(section_pitch)), 1) if len(section_pitch) else None
        pitch_span = None
        melody_direction = "数据不足"
        if len(section_pitch) >= 8:
            pitch_span = round(float(np.percentile(section_pitch, 90) - np.percentile(section_pitch, 10)), 1)
            if section_times[-1] - section_times[0] >= 2:
                slope = float(np.polyfit(section_times, section_pitch, 1)[0] * 10)
            else:
                slope = 0.0
            if pitch_span < 1.5:
                melody_direction = "平稳"
            elif slope > 0.8:
                melody_direction = "上行"
            elif slope < -0.8:
                melody_direction = "下行"
            else:
                melody_direction = "起伏"
        observations = []
        if segments:
            delta = energy - segments[-1]["energy_db"]
            if abs(delta) > 2:
                observations.append(f"相较上一段，平均能量{'升高' if delta > 0 else '降低'}约 {abs(delta):.1f} dB；这不等同于配器增减。")
            else:
                observations.append("平均能量与上一段接近，未出现明显的响度台阶。")
        else:
            observations.append(f"该段平均电平 {energy:.1f} dBFS，作为后续段落比较的起点。")
        observations.append(f"检测到的起音密度约 {density:.1f} 次/秒；可能同时包含鼓击、拨弦与人声音节。")
        valid = mask & np.isfinite(midi)
        midpoint = (start + end) / 2
        early = midi[valid & (times < midpoint)]
        late = midi[valid & (times >= midpoint)]
        if len(early) > 10 and len(late) > 10:
            shift = float(np.median(late) - np.median(early))
            direction = "上移" if shift > 2 else "下移" if shift < -2 else "基本持平"
            observations.append(f"后半段主导音高的中位数相对前半段{direction}；混音谐波会干扰，不能据此断定主旋律走向。")
        if pitch_span is not None:
            observations.append(f"段内主导音高代理的 P10–P90 跨度约 {pitch_span:.1f} 半音，整体趋势偏“{melody_direction}”；这是谱峰代理，不是主旋律转写。")
        else:
            observations.append("有效音高观测不足，无法估计该段的旋律轮廓。")
        segments.append({"id": f"S{index}", "start": round(start, 2), "end": round(end, 2),
                         "energy_db": energy, "brightness_hz": brightness,
                         "onsets_per_second": round(density, 2), "pitch_midi": pitch,
                         "pitch_span_semitones": pitch_span, "melody_direction": melody_direction,
                         "_chroma": chroma[:, mask].mean(axis=1), "observations": observations})
    if len(segments) > 1:
        profiles = np.asarray([segment.pop("_chroma") for segment in segments])
        norms = np.linalg.norm(profiles, axis=1, keepdims=True)
        unit = np.divide(profiles, norms, out=np.zeros_like(profiles), where=norms > 1e-9)
        scores = unit @ unit.T
        for index, segment in enumerate(segments):
            other = max((j for j in range(len(segments)) if j != index), key=lambda j: scores[index, j])
            similarity = round(float(np.clip(scores[index, other], 0, 1)), 2)
            segment.update(similar_segment=segments[other]["id"], similarity=similarity,
                           similarity_label="音级分布接近" if similarity >= 0.95 else "音级分布部分相似" if similarity >= 0.85 else "音级分布差异明显")
    else:
        for segment in segments:
            segment.pop("_chroma")
            segment.update(similar_segment=None, similarity=None, similarity_label="无可比段")
    active = rms_db[rms_db > float(np.max(rms_db)) - 45]
    dynamic_range = round(float(np.percentile(active, 95) - np.percentile(active, 10)), 1)
    waveform = [round(float(np.max(np.abs(part))), 4) for part in np.array_split(y, min(900, len(y)))]
    energy_trace, pitch_trace = [], []
    for second in np.arange(0, duration, max(0.5, duration / 600)):
        mask = (times >= second) & (times < second + max(0.5, duration / 600))
        if np.any(mask):
            energy_trace.append({"time": round(float(second), 2), "db": round(float(np.mean(rms_db[mask])), 1)})
            values = midi[mask & np.isfinite(midi)]
            if len(values):
                pitch_trace.append({"time": round(float(second), 2), "midi": round(float(np.median(values)), 1)})
    warnings = [
        "信号指标不能识别具体乐器、和弦或主旋律；预训练曲风标签独立列出，也不是确认事实。",
        "分析和云端采样均使用 22.05 kHz 单声道代理音频；电平不代表原始母带，不能评价立体声场或完整高频。",
        "段落由声学变化启发式切分，不自动等同于前奏、主歌或副歌。",
        "主导音高来自混音频谱峰值，可能跟随伴奏或泛音，不是人声转录。",
        "动态跨度为活跃帧电平 P95−P10，非专业响度范围 LRA；亮度仅按 11.025 kHz 分析带宽计算。",
    ]
    if np.max(np.abs(y)) >= 0.989:
        warnings.append("采样峰值接近 0 dBFS；是否削波仍需查看波形或试听，不能直接判定失真。")
    loudest = max(segments, key=lambda item: item["energy_db"])
    summary = [
        f"全曲约 {duration:.1f} 秒，按声学变化划分为 {len(segments)} 个分析区间。",
        f"{loudest['id']}（{loudest['start']:.1f}–{loudest['end']:.1f} 秒）平均能量最高，可优先试听这一段。",
        f"活跃帧电平跨度约 {dynamic_range:.1f} dB；该数值描述起伏，不评价作品好坏。",
    ]
    progress("分离谐波与打击成分，生成可回听音轨", 75)
    try:
        separation = separate_hpss(y, sr, normalized.parent)
    except Exception:
        separation = {"status": "failed", "method": "HPSS", "sample_rate": sr, "stems": [],
                      "message": "成分分离未完成，本地指标仍可使用。", "limitations": list(SEPARATION_LIMITATIONS)}
    progress("运行本地预训练曲风模型（实验性提示）", 86)
    try:
        music_tags = analyze_tags(y, sr)
    except Exception:
        music_tags = {"status": "failed", "model": "EffnetDiscogs / Discogs400（实验性）",
                      "source": "", "license": "CC BY-NC-SA 4.0（非商用）", "labels": [], "segments": [],
                      "message": "曲风模型未能完成推理，本地信号分析与回听仍可使用。",
                      "limitations": ["模型未返回标签，不能据此推断曲风；来源与许可见 models/source.json。"]}
    progress("整理本地证据", 95)
    return {
        "filename": filename, "duration": round(duration, 2), "sample_rate": sr,
        "metrics": {"bpm": bpm, "bpm_note": bpm_note, "key_candidate": key_candidate,
                    "key_note": key_note, "dynamic_range_db": dynamic_range,
                    "peak_dbfs": db(np.max(np.abs(y))), "rms_dbfs": overall_rms_db,
                    "brightness_hz": round(float(np.mean(centroid)), 1)},
        "waveform": waveform, "energy": energy_trace, "pitch_contour": pitch_trace,
        "segments": segments, "local_summary": summary, "warnings": warnings,
        "separation": separation, "music_tags": music_tags, "sampling_plan": sampling_plan(len(y), sr),
        "review": None, "coverage": [],
    }


def choose_boundaries(times, energy, chroma, centroid, duration: float) -> list[float]:
    if duration < 16:
        return [0.0, duration]
    seconds = np.arange(min(math.ceil(duration), math.floor(float(times[-1])) + 1), dtype=float)
    features = []
    for second in seconds:
        mask = (times >= second) & (times < second + 1)
        features.append(np.r_[np.mean(energy[mask]), np.mean(centroid[mask]), np.mean(chroma[:, mask], axis=1)])
    features = np.asarray(features)
    normalized = (features - features.mean(axis=0)) / np.maximum(features.std(axis=0), 0.1)
    smooth = median_filter(normalized, size=(3, 1))
    novelty = np.linalg.norm(np.diff(smooth, axis=0), axis=1)
    peaks, _ = find_peaks(novelty, distance=8, prominence=max(0.5, float(np.std(novelty)) * 0.7))
    target = min(8, max(1, int(duration / 22)))
    ranked = sorted(peaks + 1, key=lambda frame: novelty[frame - 1], reverse=True)
    chosen: list[float] = []
    for point in ranked:
        if len(chosen) >= target:
            break
        if 6 <= point <= duration - 6 and all(abs(point - other) >= 8 for other in chosen):
            chosen.append(float(point))
    if not chosen:
        chosen = [float(point) for point in np.arange(24, duration - 6, 24)][:8]
    return [0.0, *sorted(chosen), duration]


def demo_audio() -> bytes:
    sr = SAMPLE_RATE
    duration = 32
    audio = np.zeros(sr * duration, dtype=np.float64)
    rng = np.random.default_rng(17)
    progression = [(48, 52, 55), (45, 48, 52), (53, 57, 60), (43, 47, 50)]
    notes = [64, 67, 69, 67, 64, 62, 60, 62, 65, 69, 72, 69, 67, 65, 62, 59]
    for bar in range(16):
        start = bar * 2 * sr
        t = np.arange(2 * sr) / sr
        env = np.minimum(t / 0.03, 1) * np.minimum((2 - t) / 0.3, 1)
        gain = 0.07 if bar < 8 else 0.11
        for note in progression[bar % 4]:
            f = 440 * 2 ** ((note - 69) / 12)
            audio[start:start + len(t)] += gain * env * (np.sin(2 * np.pi * f * t) + 0.2 * np.sin(4 * np.pi * f * t))
        for beat in range(4):
            pos = start + int(beat * 0.5 * sr)
            drum_t = np.arange(int(0.18 * sr)) / sr
            kick = 0.24 * np.exp(-drum_t * 28) * np.sin(2 * np.pi * (65 * drum_t - 45 * drum_t ** 2))
            audio[pos:pos + len(kick)] += kick
            if bar >= 8:
                tick = rng.normal(0, 0.035, int(sr * 0.04)) * np.linspace(1, 0, int(sr * 0.04))
                audio[pos:pos + len(tick)] += tick
            note = notes[(bar * 2 + beat // 2) % len(notes)] + (12 if bar >= 8 else 0)
            tone_t = np.arange(int(sr * 0.43)) / sr
            freq = 440 * 2 ** ((note - 69) / 12)
            tone = 0.13 * np.sin(2 * np.pi * freq * tone_t) * np.sin(np.pi * tone_t / 0.43) ** 2
            audio[pos:pos + len(tone)] += tone
    audio *= 0.84 / max(float(np.max(np.abs(audio))), 1)
    buffer = io.BytesIO()
    sf.write(buffer, audio.astype(np.float32), sr, format="WAV", subtype="PCM_16")
    return buffer.getvalue()

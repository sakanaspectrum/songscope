"""Local-only source separation orchestration (no ML imports in the web process)."""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

KINDS = {"vocals": "人声", "drums": "鼓", "bass": "贝斯", "other": "其他"}
METHOD = "Demucs htdemucs（本地四轨分离）"


def state(status="idle", message="按需启动本地四轨分离。", **extra):
    return {"status": status, "message": message, "stems": [], "method": METHOD,
            "device": None, "elapsed_seconds": None, **extra}


def python_path(root: Path) -> Path:
    return root / ".venv-separation" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def capability(root: Path) -> dict:
    if not python_path(root).is_file():
        return state("unavailable", "未安装独立分离环境；不会自动安装或下载模型。")
    # htdemucs resolves this signature in a local Demucs repository. No remote fallback.
    repo = root / "models" / "demucs"
    weights = list(repo.glob("955717e8-*.th"))
    if not any(p.is_file() and not p.is_symlink() and p.stat().st_size > 0 for p in weights):
        return state("unavailable", "缺少本地 htdemucs 权重；不会自动下载模型。")
    if not (repo / "htdemucs.yaml").is_file() or (repo / "htdemucs.yaml").is_symlink():
        return state("unavailable", "缺少本地 htdemucs 模型清单；不会自动下载模型。")
    return state("idle", "本地四轨分离可用，按需运行，不调用云服务。")


def safe_file(directory: Path, relative: str) -> Path:
    base = directory.resolve()
    target = directory / relative
    if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(base):
        raise ValueError("音频文件不可用。")
    for parent in target.parents:
        if parent == directory:
            break
        if parent.is_symlink():
            raise ValueError("音频路径不可用。")
    return target


def source_file(directory: Path) -> Path:
    from .audio_analysis import ALLOWED_EXTENSIONS
    for suffix in sorted(ALLOWED_EXTENSIONS):
        if (directory / f"source{suffix}").exists():
            return safe_file(directory, f"source{suffix}")
    raise ValueError("原始上传音频不可用，请重新上传。")


def run_separation(root: Path, directory: Path, job_id: str, duration: float) -> dict:
    source = source_file(directory)
    output = directory / "source_stems"
    if output.is_symlink():
        raise ValueError("分离输出路径不可用。")
    if output.exists():
        shutil.rmtree(output)
    output.mkdir()
    started = time.monotonic()
    try:
        subprocess.run([str(python_path(root)), str(root / "tools" / "separate_worker.py"),
                        "--source", str(source), "--output", str(output),
                        "--repo", str(root / "models" / "demucs")],
                       check=True, capture_output=True, timeout=1800, cwd=str(root))
        metadata = json.loads(safe_file(output, "result.json").read_text(encoding="utf-8"))
        if metadata.get("device") not in {"cuda", "cpu"}:
            raise ValueError("无效分离设备。")
        import soundfile as sf
        shape = None
        for kind in KINDS:
            path = safe_file(output, f"{kind}.wav")
            info = sf.info(path)
            if (info.subtype != "FLOAT" or info.channels not in {1, 2} or info.frames <= 0
                    or not math.isfinite(duration) or abs(info.duration - duration) > .1):
                raise ValueError("分离音频长度不匹配。")
            current = (info.frames, info.samplerate, info.channels)
            if shape is not None and shape != current:
                raise ValueError("分离音轨不同步。")
            shape = current
            import numpy as np
            with sf.SoundFile(path) as handle:
                for block in handle.blocks(blocksize=65536, dtype="float32"):
                    if not np.isfinite(block).all():
                        raise ValueError("分离音频包含无效采样。")
        return state("ready", "四轨已就绪；分离可能存在串音或伪影。",
                     device=metadata["device"], elapsed_seconds=round(time.monotonic() - started, 2),
                     stems=[{"id": k, "label": label, "audio_url": f"/api/source-audio/{job_id}/{k}"}
                            for k, label in KINDS.items()])
    except BaseException:
        shutil.rmtree(output, ignore_errors=True)
        raise

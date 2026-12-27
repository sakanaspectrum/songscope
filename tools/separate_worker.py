"""Isolated local Demucs worker; --help does not import torch or demucs."""
from __future__ import annotations

import argparse
import json
import hashlib
from fractions import Fraction
import subprocess
import time
from pathlib import Path


def separate(source: Path, output: Path, repo: Path):
    import imageio_ffmpeg
    import julius
    import numpy as np
    import soundfile as sf
    import torch
    from demucs.apply import apply_model
    from demucs.htdemucs import HTDemucs
    from demucs.pretrained import get_model

    started = time.monotonic()
    output.mkdir(parents=True, exist_ok=True)
    decoded = output / "decoded.wav"
    try:
        # Decode WAV too: unusual sample rates can make rational-resampler kernels enormous.
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-threads", "1",
                        "-protocol_whitelist", "file,pipe", "-format_whitelist", "wav,mp3,flac,ogg,mov,aac",
                        "-i", str(source), "-map", "0:a:0", "-vn", "-t", "601", "-ac", "2", "-ar", "44100",
                        "-c:a", "pcm_f32le", "-y", str(decoded)],
                       check=True, capture_output=True, timeout=120)
        audio_path = decoded
        info = sf.info(audio_path)
        if info.frames <= 0 or info.samplerate <= 0 or not 0 < info.duration <= 600:
            raise ValueError("Audio must be at most 600 seconds")
        audio, sr = sf.read(audio_path, dtype="float32", always_2d=True)
        if not np.isfinite(audio).all():
            raise ValueError("Nonfinite input")
        repo = repo.resolve(strict=True)
        expected_hashes = {
            "955717e8-8726e21a.th": "8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4",
            "htdemucs.yaml": "239c445d0b14454d541ad8bd9bb271c9e536d267e8a4625208744cbb2e7bb66c",
        }
        for filename, expected in expected_hashes.items():
            path = repo / filename
            if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("Official model checksum mismatch")
        with torch.serialization.safe_globals([HTDemucs, Fraction, np.dtype,
                                               np.core.multiarray.scalar, type(np.dtype(np.float64))]):
            model = get_model("htdemucs", repo=repo)
        device = "cuda" if torch.cuda.is_available() else "cpu"
        model.to(device).eval()
        wave = torch.from_numpy(audio.T.copy())
        if model.audio_channels == 1:
            wave = wave.mean(dim=0, keepdim=True)
        elif wave.shape[0] == 1:
            wave = wave.expand(model.audio_channels, -1)
        elif wave.shape[0] != model.audio_channels:
            wave = wave.mean(dim=0, keepdim=True).expand(model.audio_channels, -1)
        wave = julius.resample_frac(wave, sr, model.samplerate)
        reference = wave.mean(dim=0)
        mean = reference.mean()
        scale = reference.std().clamp(min=1e-6)
        with torch.inference_mode():
            estimates = apply_model(model, ((wave - mean) / scale)[None], device=device,
                                    split=True, segment=5, shifts=0, overlap=.25,
                                    num_workers=0, progress=False)[0].cpu() * scale + mean
        if estimates.shape[-1] != wave.shape[-1] or not torch.isfinite(estimates).all():
            raise ValueError("Invalid output length or samples")
        if abs(estimates.shape[-1] / model.samplerate - info.duration) > 2 / model.samplerate:
            raise ValueError("Duration mismatch")
        kinds = ("vocals", "drums", "bass", "other")
        if set(model.sources) != set(kinds):
            raise ValueError("Unexpected model sources")
        for kind in kinds:
            sf.write(output / f"{kind}.wav", estimates[model.sources.index(kind)].numpy().T,
                     model.samplerate, subtype="FLOAT")
        metadata = {"method": "htdemucs", "device": device, "samplerate": model.samplerate,
                    "channels": model.audio_channels, "frames": estimates.shape[-1],
                    "duration": estimates.shape[-1] / model.samplerate,
                    "elapsed_seconds": round(time.monotonic() - started, 3), "stems": list(kinds)}
        (output / "result.json").write_text(json.dumps(metadata, allow_nan=False), encoding="utf-8")
    finally:
        decoded.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Separate original audio using trusted local htdemucs weights; no downloads.")
    parser.add_argument("--source", required=True, type=Path, help="Original uploaded audio (maximum 600 seconds)")
    parser.add_argument("--output", required=True, type=Path, help="Output directory for four FLOAT WAV files and result.json")
    parser.add_argument("--repo", required=True, type=Path, help="Trusted local models/demucs repository")
    args = parser.parse_args()
    try:
        separate(args.source.resolve(strict=True), args.output.resolve(), args.repo)
    except Exception:
        parser.exit(1, "Local source separation failed. Check the local environment, model and audio.\n")


if __name__ == "__main__":
    main()

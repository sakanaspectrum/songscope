import argparse
import json
import tempfile
import time
from datetime import datetime
from pathlib import Path

from songscope.audio_analysis import ALLOWED_EXTENSIONS, MAX_UPLOAD, analyze_audio


def evidence_errors(result):
    errors = []
    try:
        json.dumps(result, allow_nan=False)
    except ValueError:
        errors.append("结果包含非有限数值")
    segments = result["segments"]
    if not segments or segments[0]["start"] != 0 or abs(segments[-1]["end"] - result["duration"]) > 0.01:
        errors.append("证据段未覆盖音频首尾")
    previous = 0
    for segment in segments:
        if segment["start"] != previous or not 0 <= segment["start"] < segment["end"] <= result["duration"]:
            errors.append(f"{segment['id']} 时间边界无效或不连续")
        if not segment["observations"]:
            errors.append(f"{segment['id']} 缺少观测")
        previous = segment["end"]
    if len({segment["id"] for segment in segments}) != len(segments):
        errors.append("证据 ID 重复")
    if not result["warnings"] or not result["waveform"]:
        errors.append("缺少能力边界或波形")
    for key in ("energy", "pitch_contour"):
        if any(not 0 <= item["time"] < result["duration"] + 0.01 for item in result[key]):
            errors.append(f"{key} 时间越界")
    plan = result["sampling_plan"]
    if not 1 <= len(plan) <= 4 or sum(clip["end"] - clip["start"] for clip in plan) > 96.01:
        errors.append("采样计划数量或总时长超出预算")
    for clip in plan:
        if not 0 <= clip["start"] < clip["end"] <= result["duration"] + 0.01 or clip["end"] - clip["start"] > 24.002:
            errors.append("采样计划时间边界无效")
    tags = result.get("music_tags", {})
    if tags.get("status") == "ready":
        labels = list(tags["labels"])
        for segment in tags["segments"]:
            if not 0 <= segment["start"] < segment["end"] <= result["duration"] + 0.01:
                errors.append("模型标签片段时间越界")
            labels.extend(segment["labels"])
        if not labels or any(not 0 <= label["score"] <= 1 for label in labels):
            errors.append("模型标签分数无效")
    if result["separation"]["status"] == "ready" and {stem["id"] for stem in result["separation"]["stems"]} != {"harmonic", "percussive"}:
        errors.append("成分分离已完成但缺少音轨")
    return errors


def run_batch(source: Path, output: Path, limit: int = 10):
    paths = sorted(path for path in source.iterdir() if path.is_file() and path.suffix.lower() in ALLOWED_EXTENSIONS)
    if not paths:
        raise ValueError("目录中没有支持的音频文件。")
    output.mkdir(parents=True, exist_ok=False)
    items = []
    for index, path in enumerate(paths[:limit], 1):
        started = time.monotonic()
        item = {"filename": path.name, "human_listening": "待抽听", "cloud_review": "未调用"}
        try:
            if path.stat().st_size > MAX_UPLOAD:
                raise ValueError("文件超过 64 MiB")
            with tempfile.TemporaryDirectory(prefix="songscope-check-") as folder:
                result = analyze_audio(path, Path(folder) / "audio.wav", path.name, lambda *args: None)
            errors = evidence_errors(result)
            item.update(status="failed" if errors else "passed", errors=errors)
            report_name = f"{index:02d}.json"
            (output / report_name).write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            ranked = sorted(result["segments"], key=lambda segment: segment["energy_db"], reverse=True)
            selected = {result["segments"][0]["id"], ranked[0]["id"], result["segments"][-1]["id"]}
            item.update(report=report_name, duration=result["duration"],
                        separation_status=result["separation"]["status"],
                        music_tags_status=result.get("music_tags", {}).get("status", "unavailable"), listen_checks=[
                {"id": segment["id"], "start": segment["start"], "end": min(segment["end"], segment["start"] + 12),
                 "check": "对照原音频核查能量、起音描述；不要将声学区间当作主歌或副歌。"}
                for segment in result["segments"] if segment["id"] in selected])
        except Exception as exc:
            item.update(status="failed", errors=[str(exc)])
        item["elapsed_seconds"] = round(time.monotonic() - started, 2)
        items.append(item)
        print(f"[{index}/{min(limit, len(paths))}] {item['status']}: {path.name}")
    summary = {
        "created_at": datetime.now().astimezone().isoformat(),
        "scope": "仅检查本地分析结构、数值和时间边界，不证明音乐判断准确；未调用云端、未完成人工抽听。",
        "requested_count": limit, "tested_count": len(items), "enough_examples": len(items) >= limit,
        "passed_count": sum(item["status"] == "passed" for item in items),
        "separation_ready_count": sum(item.get("separation_status") == "ready" for item in items),
        "music_tags_ready_count": sum(item.get("music_tags_status") == "ready" for item in items), "files": items,
    }
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description="SongScope 本地批量检查；不调用云端，不替代抽听。")
    parser.add_argument("--songs", type=Path, required=True, help="包含已授权音频的目录")
    parser.add_argument("--output", type=Path, help="新的输出目录；不会覆盖已有目录")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    if not args.songs.is_dir() or not 1 <= args.limit <= 100:
        parser.error("--songs 必须是已有目录，--limit 必须为 1–100。")
    output = args.output or Path(__file__).resolve().parents[1] / "artifacts" / "validation" / "batches" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    try:
        summary = run_batch(args.songs, output, args.limit)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Report: {output / 'summary.json'}")
    return 0 if summary["passed_count"] == summary["tested_count"] and summary["enough_examples"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

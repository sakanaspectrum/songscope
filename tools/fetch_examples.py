import argparse
import json
from importlib.resources import files
from pathlib import Path
from urllib.parse import quote

import pooch

KEYS = ["brahms", "choice", "fishin", "nutcracker", "pistachio", "sweetwaltz", "trumpet", "vibeace"]
BASE_URL = "https://librosa.org/data/audio/"


def main():
    parser = argparse.ArgumentParser(description="下载 librosa 登记的 8 个开放音乐示例，保留署名并校验 SHA-256；不上传音频。")
    parser.add_argument("--accept-noncommercial", action="store_true", help="确认仅用于非商业研究测试，并遵守各样本许可")
    args = parser.parse_args()
    if not args.accept_noncommercial:
        parser.error("部分样本为 CC BY-NC；阅读文档后，使用 --accept-noncommercial 确认非商业测试用途。")
    resource = files("librosa.util") / "example_data"
    index = json.loads((resource / "index.json").read_text(encoding="utf-8"))
    registry = dict(line.split() for line in (resource / "registry.txt").read_text().splitlines() if line.strip())
    directory = Path(__file__).resolve().parents[1] / "artifacts" / "examples"
    directory.mkdir(parents=True, exist_ok=True)
    records = []
    for key in KEYS:
        item = {"key": key, "description": index[key]["desc"], "status": "failed"}
        try:
            for suffix in (".txt", ".ogg"):
                name = index[key]["path"] + suffix
                url = BASE_URL + quote(name)
                path = pooch.retrieve(url=url, known_hash="sha256:" + registry[name], path=directory,
                                      fname=name, downloader=pooch.HTTPDownloader(timeout=30), progressbar=False)
                if suffix == ".txt":
                    item["attribution"] = Path(path).read_text(encoding="utf-8")
                    item["license_file"] = name
                else:
                    item.update(filename=name, source=url, sha256=registry[name], status="downloaded")
        except Exception as exc:
            item["error"] = str(exc)
        records.append(item)
        print(f"{key}: {item['status']}", flush=True)
    manifest = {"source": "librosa 0.11 example registry", "scope": "8 个音乐示例，包含独奏 loop 和截取分轨；不是 10 首完整歌曲验收，尚未人工抽听。",
                "license_notice": "仅用于非商业研究；传播样本须保留署名并逐项遵守许可。Choice 的上游文字与链接许可版本不一致，保留原文，不擅自合并。",
                "files": records}
    (directory / "sources.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(item["status"] == "downloaded" for item in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())

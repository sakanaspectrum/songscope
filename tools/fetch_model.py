import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen


def main():
    parser = argparse.ArgumentParser(description="恢复官方 EffnetDiscogs 权重；仅下载并校验，不执行远程代码。")
    parser.add_argument("--accept-noncommercial", action="store_true", help="确认已阅读 models/source.json 中的非商业使用许可")
    args = parser.parse_args()
    if not args.accept_noncommercial:
        parser.error("模型为 CC BY-NC-SA 4.0；确认非商业用途后使用 --accept-noncommercial。")
    directory = Path(__file__).resolve().parents[1] / "models"
    metadata = json.loads((directory / "source.json").read_text(encoding="utf-8"))
    target = directory / metadata["file"]
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != metadata["sha256"]:
            parser.error("已有模型与登记哈希不符；为避免覆盖你的文件，请先手动移走并核查来源。")
        print("Model is already present and verified.")
        return 0
    with urlopen(metadata["source"], timeout=60) as response:
        data = response.read(metadata["size_bytes"] + 1)
    if len(data) != metadata["size_bytes"] or hashlib.sha256(data).hexdigest() != metadata["sha256"]:
        parser.error("下载的模型大小或 SHA-256 不匹配，未保存。")
    with target.open("xb") as handle:
        handle.write(data)
    print(f"Verified model: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

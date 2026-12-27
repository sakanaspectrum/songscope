# SongScope / 听见结构

本机运行的音乐结构听辨与分析工作台：用信号分析建立带时间戳的声学证据，用预训练模型提供曲风提示，按需在本地拆分人声/鼓/贝斯/其他四轨，并可选调用云端音频模型对采样片段做结构化解释。不从零训练模型，不把网上乐评当标准答案，也不输出“客观总分”。

> **协作说明**：本项目代码主要由 AI 辅助生成；本人负责产品需求定义、三视图交互流程、功能边界约束与实际体验验收。
> 详细架构与接口见 [docs/implementation.md](docs/implementation.md)，分轮验证与已知限制见 [docs/validation.md](docs/validation.md)。

---

## 界面预览

以下截图均在本地运行环境中使用开源授权样例音频（`Karissa_Hobbs_-_Lets_Go_Fishin.ogg`）生成，未包含任何云端密钥或个人曲库信息。

**歌曲总览与共用回听台**：导入音频、恢复已保存学习项目、查看状态摘要，右侧回听台在三个页签间保持常驻。

![歌曲总览与共用回听台](docs/images/overview.png)

**听辨练习室**：选择学习视角后，在时间线上框选 A/B 片段做循环与保留音高减速对照，并按需切换本地四分轨（混音 / 人声 / 鼓 / 贝斯 / 其他伴奏），先写下自己的听感再展开概念卡与模型线索。

![听辨练习室](docs/images/listening-room.png)

---

## 核心产品设计决策

- **三视图共用回听台，切页不中断播放**：工作台拆分为「歌曲总览」「听辨练习室」「证据明细」，共享同一播放器、片段尾自动暂停、循环和波形定位，避免对照听歌时反复找回进度。
- **把数值证据、模型推断和乐理概念分开**：拒绝输出伪“客观总分”。声学分段与能量走势标作可核查证据，预训练曲风与云评明确标注“非确认事实”，18 张概念卡附教材或教学来源且不代表当前歌曲一定使用了该手法。
- **本地四分轨按需启用、环境隔离**：默认用轻量级 HPSS 提供谐波/打击两路辅助，普通电脑即可直接运行；本地 Demucs 四分轨运行在独立的 `.venv-separation` 子进程环境中，加载前校验权重 SHA-256，缺少 GPU 或权重时只禁用分轨而不影响主功能。
- **云端能力默认克制、安全边界明确**：云评默认可随时关闭，单次请求最多发送 4 段、合计不超过 96 秒采样；密钥优先仅单次使用，显式保存时写入 Windows 凭据管理器，不落盘到仓库或前端存储；请求失败或超时不自动重试，避免意外扣费。
- **桌面级本地使用体验**：Windows 下可通过 `launch.vbs` 无黑窗单窗口启动（重复点击复用已有服务），页面底部提供显式「停止本机服务」按钮用于优雅退出并清理临时音频。

---

## 快速开始

支持格式：`WAV`、`MP3`、`FLAC`、`OGG`、`M4A`、`AAC`（单文件上限 64 MiB，时长 3 秒至 10 分钟）。无需准备本地音乐也可点击界面中的「试用合成演示音频」体验 32 秒测试信号分析。

### 1. 安装基础运行环境（Windows）

在项目根目录运行：

```bat
setup.cmd
```

脚本会创建 `.venv-runtime` 并安装 [requirements.txt](requirements.txt) 中的锁定依赖（优先使用 `uv`，未安装时回退至 Windows Python Launcher `py -3.10`）。其他平台可直接用 Python 3.10 创建虚拟环境后执行 `pip install -r requirements.txt`。

### 2. 启动工作台

```bat
.venv-runtime\Scripts\python.exe start.py
```

或直接双击 `start.cmd`。服务默认监听 `http://127.0.0.1:8765` 并自动打开工作台窗口。

### 3. 可选：下载预训练模型与配置本地四分轨

仓库不包含大体积权重文件，基础信号分析在无权重时仍可运行：

- **曲风提示模型（EffnetDiscogs ONNX，约 18 MB，非商用许可）**：阅读 `models/source.json` 并确认许可后执行：

  ```bat
  .venv-runtime\Scripts\python.exe -m tools.fetch_model --accept-noncommercial
  ```

- **本地 GPU/CPU 四分轨（Demucs `htdemucs`，约 80 MB 权重 + 独立环境）**：按 [models/demucs/source.json](models/demucs/source.json) 与 [requirements-separation.txt](requirements-separation.txt) 创建独立的 `.venv-separation` 环境并放置已校验哈希的官方权重文件，无需改动主运行环境。

### 4. 运行自动化测试

```bat
.venv-runtime\Scripts\python.exe -m pytest tests -q
```

或双击 `test.cmd`（会同时将 JUnit XML 报告写入 `artifacts/validation/reports/`）。

---

## 能力与限制

| 能力 | 当前做法 | 不应据此声称 |
|---|---|---|
| 节拍 / 调性 | 信号估计、模板候选 | 确定 BPM、确定和弦、自动识别转调 |
| 电平 / 音高走势 | RMS、频谱峰值代理 | 专业 LRA/LUFS、准确主旋律转写 |
| 曲风提示 | 官方 Discogs400 预训练 ONNX，实验性前处理移植 | 已校准概率、确认乐器、准确风格真值 |
| 成分音轨 | HPSS 两路辅助 + 按需 Demucs 人声/鼓/贝斯/其他四路 | 录音棚原轨、任意乐器独立轨、无串音 |
| 云端乐评 | 用户授权后的混音采样片段 + 本地证据 | 听过未采样部分、专业人士已审核 |
| 批量验收 | 时间边界、有限数值、格式、模块状态检查 | 自动证明乐评审美水平 |

**重要说明**：

- 信号分析、混音回听和云端采样使用 22.05 kHz 单声道代理；Demucs 单独从上传原音频解码并输出 44.1 kHz 双声道（单声道输入不恢复立体声）。两者不适合拿来做原始音质对比。
- 曲风模型前处理尚未与 Essentia 官方实现逐数值对齐，使用前建议用已知曲风样本复核。
- 四条 FLOAT WAV 分轨约占每分钟 81 MiB，保存长曲目学习项目需要预留相应磁盘空间。
- 准确主旋律转写、自动和弦识别与多首自选曲目的人工抽听验收仍不在当前版本覆盖范围内。

---

## 仓库结构

```text
songscope/
├─ songscope/                   后端 Python 包（FastAPI + 音频分析 + 安全边界）
│  ├─ app.py                    HTTP API、任务生命周期、安全校验
│  ├─ audio_analysis.py         音频解码、信号特征、分段证据与主流程编排
│  ├─ music_tags.py             官方 EffnetDiscogs ONNX 曲风提示
│  ├─ separation.py             HPSS 谐波 / 打击形态分离
│  ├─ stem_learning.py          本地四分轨隔离任务与输出校验
│  ├─ library.py                学习项目的原子保存与跨重启恢复
│  ├─ sampling.py               云端采样计划的唯一实现
│  ├─ credentials.py            可选 Windows 凭据管理器存取
│  └─ cloud_review.py           云端音频请求与结构化输出校验
├─ static/                      原生 HTML/CSS/JS 三视图工作台与图标
├─ tests/                       自动化测试套件（含 API、安全、四分轨与启动器回归）
├─ tools/                       模型/示例下载、批量验收、独立分轨 worker 与快捷方式脚本
├─ models/                      模型来源清单、标签表与哈希配置（权重本身已忽略）
├─ docs/                        实现说明、分轮验证记录与界面截图
├─ requirements.txt             主运行环境锁定依赖
├─ requirements-separation.txt  本地四分轨独立环境锁定依赖
├─ setup.cmd / start.py / start.cmd / test.cmd
├─ desktop.cmd / launch.vbs     Windows 桌面无黑窗快捷方式工具
└─ LICENSE                      MIT 开源协议
```

> 运行时生成的虚拟环境（`.venv-runtime/`、`.venv-separation/`）、学习项目与验证产物（`artifacts/`）、模型二进制权重（`models/*.onnx`、`models/demucs/*.th`）以及本地环境变量文件均已列入 `.gitignore`，不随仓库提交。

---

## 许可说明

- **本项目源代码**：采用 [MIT License](LICENSE)。
- **第三方预训练权重与开放示例**：不包含在本仓库内，也不适用上述 MIT 许可。EffnetDiscogs 权重及部分公开音频示例带有**非商业用途限制**（详见 [models/source.json](models/source.json)）；Demucs `htdemucs` 权重来源、哈希与上游仓库记录见 [models/demucs/source.json](models/demucs/source.json)。请勿在未确认上游许可的情况下将其直接用于商业产品。

---

## 运维与进阶使用说明

<details>
<summary>Windows 桌面无黑窗快捷方式与退出方式</summary>

1. 双击项目内的 `desktop.cmd` 可在桌面创建 **SongScope** 快捷方式（该脚本只用于创建/重建入口，不是日常启动按钮）。
2. 日常双击桌面图标通过 `launch.vbs` 隐藏启动本机服务并打开独立 Edge 应用窗口（无 Edge 时回退默认浏览器）；服务已运行时重复双击会直接复用窗口，不重复启动进程。
3. 关闭浏览器窗口不会停止本机服务。要彻底退出，请点击页面底部的 **停止本机服务**，后端会优雅关闭并清理临时音频目录；通过 `start.cmd` 启动时也可在控制台按 `Ctrl+C`。分轨运行中退出需等待子进程结束。
4. 如需移动项目目录，请整体迁移后重新执行 `setup.cmd` 和 `desktop.cmd`，不要只把启动脚本复制到桌面。

</details>

<details>
<summary>可选云端音频评价配置（Qwen-Omni / Gemini / OpenAI 兼容接口）</summary>

云端支持 Qwen-Omni、Gemini 和 OpenAI 兼容音频理解接口（纯文字模型或仅语音转写接口不可用）。页面默认模型名仅作起点，费用与权限以服务商为准。

以 **Qwen-Omni** 为例（接口参考：[Qwen-Omni 官方文档](https://www.alibabacloud.com/help/en/model-studio/qwen-omni)）：

1. 展开右侧「可选云端听辨」中的「配置云端服务」，选择 `Qwen-Omni`。
2. 填入你信任的公网 HTTPS **OpenAI 兼容 Base URL**（不要加 `/chat/completions`）和订阅平台实际可用的模型名。
3. 输入密钥：可仅单次使用，也可点击「保存配置与密钥」写入当前 Windows 用户的凭据管理器（保存不上传音频、不回填页面；修改 Base URL 会自动清空输入并取消授权，避免密钥误发到新地址）。
4. 若开启总览页「基础分析后自动云评」，仅对新提交的音频在本地分析完成后自动提交一次（最多 4 段、合计不超过 96 秒）；刷新页面、恢复历史项目或修改配置不会补发，失败或超时也不自动重试。希望手动确认采样计划时，关闭自动开关后再勾选手动授权提交即可。

</details>

<details>
<summary>开放测试样例下载与批量验证命令</summary>

```bat
.venv-runtime\Scripts\python.exe -m tools.fetch_examples --accept-noncommercial
.venv-runtime\Scripts\python.exe -m tools.validate_batch --songs artifacts/examples --limit 8
.venv-runtime\Scripts\python.exe -m tools.validate_batch --songs "D:\Music\authorized" --limit 10
```

- `--songs` 替换为本地拥有使用权限的音乐目录；结果写入 `artifacts/validation/batches/时间戳/`，不覆盖已有报告。
- 公开测试样例含完整音乐、截取分轨和独奏 loop，原始来源、哈希与署名信息保存在本地下载后的 `artifacts/examples/sources.json`。

</details>

<details>
<summary>隐私、数据保留与常见问题排查</summary>

- **隐私与密钥隔离**：基础分析完全在本地完成；不自动读取环境变量或其他项目的密钥。Windows 凭据管理器中保存的配置仅供本机当前 Windows 账户读写，非 Windows 系统不提供持久保存且不回退到明文文件。
- **临时文件与项目保存**：任务状态存放在内存，临时音频放在系统临时目录，完成后保留约两小时惰性清理，正常停止服务时整体清除。需要跨重启保留的歌曲请在练习室点击「保存学习项目」（写入 `artifacts/library/`，上限 30 个，笔记需手动点击保存）。
- **页面刷新与导出**：分析提交后地址栏保留任务编号，按 `F5` 可恢复同一任务（不含未保存笔记）。页首支持导出 JSON、独立可打开的 HTML 报告与 UTF-8 BOM 文本报告，均不含密钥与临时播放地址。
- **并发与端口**：单实例最多保留 12 个任务，本地分析队列上限 2 个；云评响应中断时请使用「恢复状态查询」而非重复提交。端口冲突时启动器会给出提示，请勿盲目结束未知进程。
- **部署边界**：本项目为本机单用户学习工作台，无账户鉴权与多租户隔离，请保持仅绑定 `127.0.0.1`，不要直接暴露到公网。

</details>

# ShuttleVision · 羽毛球视频复盘

本地导入 MP4，提取对抗回合，查看羽毛球轨迹、落点分区、个人训练报告与同步 3D 回放。支持 Huji 回合识别、选装 TrackNetV3 和 YOLOv8n-Pose。分析不需要云端 API；仓库不包含视频、分析记录或模型权重。

## 下载即用（推荐普通用户）

不需要安装 Python 或任何环境。从 [GitHub Releases](https://github.com/yooongchun/ShuttleVision/releases) 下载对应平台的压缩包（`ShuttleVision-<版本>-<平台>.zip` / `.tar.gz`），完整解压到任意可写目录后：

| 平台 | 启动 | 说明 |
| --- | --- | --- |
| Windows 10/11 x64 | 双击 `Start.cmd` | 若系统提示安全警告，选择「仍要运行」 |
| macOS 12+（Apple Silicon / Intel） | 双击 `Start.command` | 首次被拦截时右键 → 打开；或终端 `chmod +x Start.command` 后运行 |
| Linux x64（Ubuntu 22.04+） | `./start.sh` | 需要 `chmod +x start.sh` |

压缩包已经内置：可重定位的 Python 3.12、全部依赖与硬件加速后端（OpenVINO / ONNX Runtime，CPU/GPU/NPU 自动选择）、FFmpeg（含 H.264/AAC）、TrackNetV3 / YOLOv8n-Pose / Huji / InpaintNet 模型权重，以及快速识别和导出所需的一切。整个使用过程**不需要联网**。

- 解压后首次启动会生成 `data/`；如果程序目录是只读的（如放在 `/Applications` 或只读盘），数据会自动改存到用户目录（Windows `%LOCALAPPDATA%\ShuttleVision\data`、macOS `~/Library/Application Support/ShuttleVision/data`、Linux `~/.local/share/shuttlevision/data`），`--check` 会显示实际数据位置。
- 升级版本时直接下载新的压缩包解压，将旧的 `data/` 文件夹复制到新目录即可保留比赛与分析缓存（或设置 `SHUTTLE_DATA` 指向旧数据目录）。
- 模型权重许可提醒见包内 `THIRD_PARTY_NOTICES.md`（Huji 与 YOLOv8n-Pose 标注 AGPL-3.0）。

## 三平台快速开始（从源码运行）

使用 64 位 Python 3.10–3.14（推荐 3.12）、支持 H.264/AAC 的浏览器和可写的项目目录。首次执行 `--setup` 创建项目独立的 `.venv`，安装依赖、下载并转换模型（Huji 回合分类器、TrackNetV3、YOLOv8n-Pose，以及可用时的轨迹补全 InpaintNet），然后自动自检；不会安装系统软件。安装需要网络或本地 pip 包源。之后日常分析可离线运行。

| 平台 | 首次安装（在仓库目录中） | 日常启动 | 环境自检 |
| --- | --- | --- | --- |
| Windows PowerShell | `.\Start.cmd --setup` | 双击 `Start.cmd` | `.\Start.cmd --check` |
| macOS 终端 | `./Start.command --setup` | 双击 `Start.command` 或终端运行 | `./Start.command --check` |
| Ubuntu 终端 | `./start.sh --setup` | `./start.sh` | `./start.sh --check` |

- **Windows**：安装 Python 时启用 Python Launcher 或配置 PATH。若已有可用的本机环境，可先执行自检，不必重复安装。
- **macOS**：建议使用与本机架构匹配的 Python，例如 Homebrew `brew install python@3.12`。若 Finder 找不到它，在终端执行 `SHUTTLE_PYTHON="$(brew --prefix python@3.12)/bin/python3.12" ./Start.command --setup`。
- **Ubuntu 22.04 / 24.04**：先执行 `sudo apt update && sudo apt install python3 python3-venv`。无桌面时自动跳过打开浏览器，仍仅监听本机回环地址。
- 解压 ZIP 丢失执行权限时用 `chmod +x start.sh Start.command`，或用 `sh start.sh --setup`。如果 Windows 和 Unix 间复制了源码，不要复用另一平台的虚拟环境或本机工具。

默认打开 <http://127.0.0.1:8765/>。三种脚本都支持 `--no-browser` 和 `--port 8766`，运行时保持终端开启，按 Ctrl+C 停止。也可使用已准备好依赖的解释器直接运行 `python -I launch.py --check` 和 `python -I launch.py`。

---
**！！！！！注意：使用者看前面内容即可，开发者可以看后面内容！！！！！！！**
---

### 自检与迁移

- 自检在临时目录创建带音频的短片，验证 H.264 / AAC 编码和 MP4 解码；对已安装的模型校验 SHA-256 并实际运行一次本地推理。未安装模型不妨碍快速分析和已保存结果回放。
- FFmpeg 按 `SHUTTLE_FFMPEG` 完整路径、`local.json` 的 `ffmpeg`、工具目录、PATH、macOS Homebrew、`imageio-ffmpeg` 的顺序查找。若系统版本缺少 libx264 或 AAC，可另装完整版（`brew install ffmpeg` 或 `sudo apt install ffmpeg`），并显式指定路径。
- 停止服务后，复制 `data/` 和 `models/` 即可迁移比赛及模型。不要复制 `.venv/`、`local.json` 和旧平台二进制文件。已有分析结果无需重新推理。可用 `SHUTTLE_DATA`、`SHUTTLE_MODELS` 指定其他目录；相对路径以仓库根目录为准。
- `SHUTTLE_PYTHON` 指定首次安装使用的 Python 可执行文件；已有 `.venv` 优先。`SHUTTLE_PORT` 指定端口，命令行 `--port` 优先。只提供本机服务，不要直接暴露到公网。
- [三平台测试工作流](.github/workflows/platforms.yml) 在推送和 PR 时测试启动、自检、视频导入、分段读取和两类导出，不依赖私人录像或模型。CI 不验证真实模型或图形界面；硬件加速需在目标设备运行自检。

## 使用流程

1. **导入识别**：右上角「导入视频」可填写原视频完整路径直接引用原文件，也可选择本地 MP4 上传（小于 50 GiB）。路径引用只为原片生成代理视频 `video.mp4`，不在项目内复制原视频；原文件必须始终保留在原位置，若被移动或删除将无法回看原片和导出。选择文件上传时浏览器不提供本地完整路径，仍会保留原片副本。两种方式都优先使用 Huji YOLO11n-cls 判断捡球、过渡、对抗状态并合并对打区间；缺少模型或 ncnn 时依次回退 RallyCut 姿态/音频切分和原有 OpenCV 球影切分，完成后直接进入筛选。
2. **回合筛选**：新项目默认勾选并显示「15s+」（≥15 秒），可细分为「15–30s」（≥15、<30 秒）和「30s+」（≥30 秒）。按对抗时长分类，不含前后最多各 1 秒的剪辑余量。点击「查看全部回合」找回短片，点页首已选数量核对选择。「全选本组」只改变当前列表。拖动选区两端调整边界，拖动中间平移，起止旁的 ± 每次调整 0.1 秒。拖到时间轴边缘稍作停留可继续滚动。已勾选的相邻回合不能覆盖；松手后自动裁短未勾选的重叠片段，完全覆盖的片段及不足 0.1 秒的残段不再单列。拖动中按 Esc 取消，松手后可一次撤销整次调整。可拆分、合并、撤销；点击「新增回合」后在完整时间轴的空白处选择起点。可直接导出纯净视频，或确认后继续分析。
3. **球路分析**：选择单打或双打。识别自动使用 TrackNetV3 + OpenCV，未安装模型时用快速识别。只看二维球路无需标定；如需 3D、落点投影或姿态分析，点击「标定球场」，按远左、远右、近右、近左依次点选双打外侧线与底线的交点。底线不可见时改用前发球线。可跳过球路识别。
4. **运动员分析**：标定后分析姿态，必要时通过「确认球员身份」修正双打搭档编号或换边并填写姓名。所有分析、移动轨迹、移动热力图、训练报告和导出都默认汇总全部已识别球员，不再切换单个分析对象。开启「移动轨迹」保留本回合的半透明细线，切换回合自动清空；「移动热力图」把全部球员的位置累计为地面热度块（25 厘米网格），并在实拍画面和 3D 球场同步显示。3D 球场的「移动热力」与实拍回放的「移动热力图」是同一开关；它们与「移动轨迹」可独立开关并同时显示。拖动 3D 球场旋转、滚轮缩放，可重置视角。完成姿态分析后，实拍回放工具栏会显示「卡通头像打码」，可选择仅遮挡远端球员或全部已追踪球员；导出复盘视频和合集视频时也可勾选该选项。打码基于已追踪球员的头部位置（脸部关键点或躯干推算），姿态结果缺失或未追踪到的邻场人员不会被遮挡。
5. **综合复盘**：按原顺序连播已选回合，跳过间歇。回放控制栏慢放按钮旁的「降噪」可随时切换：开启时播放降噪后的声音，关闭时播放原声音，切换时保持播放位置、速度和播放状态。降噪使用高通滤波与自适应小波降噪，减少球馆风扇等持续背景声并保留击球声，不修改原片，首次开启时会生成带降噪音轨的回放副本。导出时可分别选择是否导出降噪音轨，并可单独勾选是否叠加人体骨架和移动热力图。点击「导出复盘视频」沿用实拍画面中全部球员的球路、初速、骨架、移动轨迹及移动热力图，不包含 3D 窗口。报告列出时长、估算击球次数、合计跑动距离和逐拍球路；点击「导出复盘报告 · PDF」在浏览器中另存为 PDF。旧项目保留原有选择和历史标注，不再展示比分。

**单打近场跟拍**：完成已选回合的运动员分析后，在「运动员分析」或「综合复盘」实拍回放上方，从「原始视角」切换为横屏 16:9（最高 1.5× 或 1.25×）或竖屏 9:16。跟拍始终以靠近镜头的一方为准，不随球员姓名或换边设置改变。镜头平滑左右移动，横屏会根据动作范围适当拉远，竖屏尽量保留原画面高度。标注期间暂时恢复原始视角。复盘导出默认沿用预览视角，也可在导出对话框单独选择。裁切可能使远场、球拍或球路出画；需要看全场时切回原始视角。筛选页纯净导出与多源合集仍使用原始视角。

回放副本、分析缓存和编辑结果保存在 `data/`，不修改原始视频；路径引用的项目只读取原视频，不复制原片。精细推理按所选区间和必要上下文执行。返回筛选修改后请重新确认，有新增片段时再次点击分析。旧项目首次打开保留全部片段和原有剪辑余量，直接进入复盘，不会再次额外添加 1 秒。自动识别和轨迹都是估算，未检出有效回合时请先手动拆分原片。

筛选快捷键：空格播放/暂停，左右逐帧，上下切换回合，I/O 设置起止，S 切换勾选，R 循环，Ctrl+Z 撤销。复盘快捷键：空格播放/暂停，左右逐帧，上下切换回合，A/D 跳转候选击球，T 切换实拍及 3D 球路拖尾（约 0.4 秒），V 切换初速标签，R 循环，Esc 取消标注。

## 多源合集

在单个项目的「回合筛选」页，勾选需要的回合并点击「加入合集」，可以从多个源项目收集回合。顶部「合集」按钮会列出合集内的回合，支持调整顺序、移除条目，并按顺序导出复盘视频。合集只保存对源项目和回合编号的引用，不复制视频文件；导出时要求合集内源视频的导出分辨率和帧率一致，缺少源项目或回合时会给出提示。

## 智能代理

新导入的项目都会生成最高 1280×720 的 `video.mp4` 预览。路径引用的项目只保存原片位置（`analysis.json` 里的 `sourcePath`），不会复制原片，也不会写入原片所在目录；上传文件的项目则继续保留 `source.mp4` 原片副本。回合筛选使用预览，精细识别和导出从原片路径读取。

智能代理至少需要为预览预留磁盘空间；选择文件上传时还需为项目内保留的原片副本预留空间。筛选后可点「查看原片」在相同时间点高清回看；若浏览器不支持原片编码，会切回代理。路径引用项目必须保留原视频在原位置且可读，不要移动或删除；不要单独删除上传项目的 `source.mp4`。旧项目继续使用原回放文件，不会凭空恢复丢失的细节。

例如 4K 60 fps 素材使用智能代理时，预览为 720p 60 fps，TrackNet 和姿态分析从原片读取所选区间及上下文，再按模型要求缩放输入；导出为 4K 60 fps。可变帧率会按识别到的平均帧率建立恒定时间轴；帧率元数据不可用时回退至 30 fps。保存的原片字节不变，但裁剪和叠加输出都会重新编码为 H.264（8-bit 4:2:0）及可选 AAC，不是无损导出，也不保证 HDR 色彩还原。

### Huji 回合分类器（可选）

模型文件和 NCNN 运行时来自 [Huji Algorithm](https://github.com/hhoao/huji-algorithm) 的 `badminton/singles` 与 `badminton/doubles`，安装脚本会从上游固定地址下载并做 SHA-256 校验：`models/huji/{singles,doubles}/model.ncnn.param`、`model.ncnn.bin`、`metadata.yaml`。模型元数据标注为 AGPL-3.0；使用时请遵守授权并在分发时保留归属。推理约每秒采样 6 帧，输出 pickball/playball/transition 概率与对打时间窗。当前单双打由已有姿态检测自动判断。

## OSS 模型同步（可选）

模型可从自己的阿里云 OSS Bucket 同步，避免每次 `--setup` 重复从 HuggingFace / GitHub / Google Drive 下载。上传和下载凭证只从环境变量或本机 `.gitignore` 中的 `local.json` 读取，不写入仓库。

设置 OSS 配置（环境变量在 PowerShell 中为 `$env:NAME = "value"`，bash/zsh 中为 `export NAME="value"`；也可写入 `local.json` 的 `oss` 对象）：

```json
{
  "oss": {
    "endpoint": "oss-cn-hangzhou-internal.aliyuncs.com",
    "bucket": "your-bucket",
    "access_key_id": "your-access-key-id",
    "access_key_secret": "your-access-key-secret",
    "prefix": "shuttlevision/models"
  }
}
```

对应环境变量：`SHUTTLE_OSS_ENDPOINT`、`SHUTTLE_OSS_BUCKET`、`SHUTTLE_OSS_ACCESS_KEY_ID`、`SHUTTLE_OSS_ACCESS_KEY_SECRET`、`SHUTTLE_OSS_PREFIX`。临时 STS 凭证可加 `SHUTTLE_OSS_SECURITY_TOKEN` / `security_token`。

上传当前本地可用的运行时模型和清单（需要 `.venv` 或已经安装依赖）：

```sh
python -I launch.py --upload-models
```

清单位于 `<prefix>/model-manifest.json`，保存每个文件的相对路径、大小和 SHA-256。上传内容包括 `tracknet3_cpu.onnx`、`yolov8n-pose/model.onnx`、Huji 单双打模型和 `inpaintnet_cpu.onnx`（本机存在时）；不会上传 `TrackNetV3_ckpts.zip`、`TrackNet_best.pt` 或其他临时文件。

随后执行正常的 `--setup` 时会优先读取 OSS 清单，已有且校验一致的文件跳过，缺失或不一致的文件下载到 `models/` 并严格校验；OSS 未配置、凭证缺失或对象损坏时打印原因，自动回退到下面的上游下载地址，不影响已有模型使用。也可手动执行：

```sh
python -I launch.py --download-models
```

Bucket 无需公开读：使用私有读权限和访问凭证即可。清单中只允许上面列出的固定相对路径，防止将远端路径写到模型目录之外。

## 可选模型

请先核对对应模型的许可条款。`--setup` 会优先同步 OSS 模型仓库，未配置或失败时自动下载并转换下面的模型（网络失败时会跳过并提示，不影响启动；之后可离线重跑）。下面命令里的 `python` 指项目的 `.venv/bin/python`（Windows 为 `.venv\Scripts\python.exe`）。若已有模型文件，可直接复制到对应目录，不需要再次转换。模型加载前校验 SHA-256；不要用其他权重覆盖同名文件。

### TrackNetV3

`--setup` 从 [ONNX 模型仓库的固定版本](https://huggingface.co/jinergenkai/badminton-analysis-web/tree/515201bcb68baa2ad76bbcf0c1aed59908b8e916) 下载 `tracknet3_fp16.onnx` 到 `models/source/`，并转换为 OpenCV CPU 兼容图 `models/tracknet3_cpu.onnx`。手动等价步骤：

```sh
python -m pip install onnx==1.23.2
python -I shuttle/setup/prepare_model.py models/source/tracknet3_fp16.onnx
```

参考 [TrackNetV3 原项目](https://github.com/qaz812345/TrackNetV3)。此转换版每次处理 8 帧，使用中值背景、RGB 归一化和零通道填充。模型和运动检测互补，候选帧数不是准确率。

### InpaintNet（轨迹补全）

TrackNetV3 的第二个模块，一个作用在轨迹坐标序列上的 1D 卷积网络，专门回填预测轨迹中短时丢失（遮挡、运动模糊）的帧，可减少球的漏识别。安装后 `--check` 会自检，识别时自动在 `combine` 前对低置信度空隙做补全。

InpaintNet 官方只发布 PyTorch 检查点（Google Drive），需要本地转换：

```sh
python -m pip install torch onnx==1.23.2
# 从 https://drive.google.com/file/d/1CfzE87a0f6LhBp0kniSl1-89zaLCZ8cA 下载
# TrackNetV3_ckpts.zip 并解压得到 InpaintNet_best.pt，或直接让 --setup 尝试下载
python -I shuttle/setup/prepare_inpaint.py path/to/InpaintNet_best.pt
```

生成 `models/inpaintnet_cpu.onnx` 与 `models/inpaintnet.sha256`（运行时校验用）。因依赖 `torch` 体积较大，`--setup` 仅在虚拟环境已装 `torch` 时自动转换，否则跳过并提示手动完成。该图用 1D 卷积，仅通过 ONNX Runtime / OpenVINO 运行，不使用 OpenCV DNN。

### YOLOv8n-Pose

`--setup` 从 [Xenova/yolov8n-pose](https://huggingface.co/Xenova/yolov8n-pose/tree/main/onnx) 下载 `onnx/model.onnx` 至 `models/yolov8n-pose/model.onnx`。模型元数据标注 [AGPL-3.0](https://ultralytics.com/license)。支持单打和实验性的四人双打追踪。

## 训练复盘与增强分析

1. **可选加速**：在项目解释器安装 `openvino`，或按硬件安装 `onnxruntime` / `onnxruntime-gpu`，运行 `--check` 查看实际后端。`SHUTTLE_DEVICE=auto` 优先使用 OpenVINO 的 Intel GPU 或 CPU，再尝试已安装的 ONNX Runtime；也可显式指定 `gpu`、`npu`、`cpu`（OpenVINO）、`cuda`、`coreml`、`ort`（ORT）或 `opencv`。初始化或推理异常会退回 OpenCV。已实测 Windows Intel GPU，其余加速设备需在目标机器验证。进度中的剩余时间只针对当前推理步骤。
2. **运动**：跑动统计跳过过短片段、缺帧和异常跳点。点击站位分区可跳到首次出现的位置。单打回中率只统计有效样本。双打交叉遮挡时可能串号，请人工确认身份。
3. **球路**：初速根据出拍后约 0.1–0.35 秒的球影反推，显示约 1.5 秒。出拍后球影不足、跨切镜或拟合不稳时留空。落点分区仅统计人工确认的场内落点。

## 项目结构

应用代码按职责放在 `shuttle/` 包中，根目录只保留启动入口和平台脚本：

```text
launch.py                 本地启动、安装、自检与模型命令入口
Start.cmd / start.sh      三平台启动脚本
shuttle/
  runtime_paths.py        仓库根目录、数据/模型/工具目录与 FFmpeg 发现
  server.py               本地 HTTP 服务、任务、持久化及导出
  core/
    vision.py             转码、运动检测、回合切分、标定与三维拟合
    media.py              代理视频与内部/外部原片路径解析、按需降噪
    workflow.py           项目步骤、选区、球员身份与旧记录兼容
    analysis.py           运动/球路指标汇总
    camera.py / flights.py / scoring.py / inference.py
  engines/
    tracknet.py           TrackNetV3/InpaintNet 推理、轨迹串联与融合
    players.py            运动员追踪、姿态与挥拍估计
    annotated.py          带标记的回放视频编码
    huji_engine.py        Huji 回合分类器与时间窗合并
    rallycut_engine.py    RallyCut 姿态/音频切分回退
    selected_inference.py 按选区执行精细推理与缓存
  setup/
    fetch_models.py       首次安装与可选模型下载编排
    model_store.py        OSS 模型上传、清单、下载校验与回退
    prepare_model.py      TrackNetV3 ONNX 适配转换
    prepare_inpaint.py    InpaintNet ONNX 转换
web/
  index.html              单页应用入口
  css/                    app.css / selection.css / insights.css
  js/                     app.js / workflow.js / selection.js / players.js ...
tests/                    使用合成输入的自动测试，无需私人视频或模型
scripts/
  build_portable.py       构建各平台自包含便携包（GitHub Releases 发布）
data/                     运行时项目数据（不纳入版本控制）
models/                   本机模型权重（不纳入版本控制）
```

常用入口：

- 启动服务：`python -I launch.py` 或 `python -m shuttle`
- 环境自检：`python -I launch.py --check`
- 查看版本：`python -I launch.py --version`
- 测试：`python -I -m unittest discover -s tests -v`
- 前端语法检查：`for f in web/js/*.js; do node --check "$f"; done`
- 构建便携包（需已执行过一次 `--setup` 以准备模型）：`python -I scripts/build_portable.py --platform win-x64`（或 `--all`）；产物输出到 `dist/` 并附 `.sha256`，同平台构建会自动运行包内 `--check`。构建下载的运行时和 wheel 缓存在 `.build-cache/`。发布到 GitHub Releases：先 `gh auth login`，再执行 `python -I scripts/build_portable.py --all --upload gh-releases`。

便携包说明：包内 `runtime/` 为可重定位的 Python 3.12（Windows 使用 python.org 官方压缩版，macOS/Linux 使用 python-build-standalone），依赖用 `pip install --target --platform ...` 按目标平台抓取并安装到 `runtime/Lib/site-packages`（跨平台构建也可在任意有网络的机器完成）；`tools/encoder/ffmpeg` 取自 `imageio-ffmpeg` wheel 内对应平台的二进制；`models/` 复制本机已校验的权重（InpaintNet 可选，缺失时给出警告）。`requirements.txt` 不再包含仅用于 OSS 同步的 `oss2`，需要时从源码执行 `pip install -r requirements-oss.txt`。

运行测试：`python -I -m unittest discover -s tests -v`。未安装 FFmpeg 时会跳过转码测试。

如使用已有工具目录，可设置 `RALLY_TOOLS`，其下可放 `opencv/` 和 `encoder/ffmpeg`（Windows 为 `ffmpeg.exe`）。可选的 `local.json` 存储本机工具位置。该文件、模型、调试素材及比赛数据均由 `.gitignore` 排除。

## 限制

遮挡、邻场干扰、出画和运动模糊可能导致误检。三维位置、身体深度和拍头方向是单目估算，挥拍候选并非动作分类；不能用于精确测速或判线。长视频的 CPU 推理可能显著慢于实时播放，建议先试短片。

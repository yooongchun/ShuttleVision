# ShuttleVision · 羽毛球视频复盘

本地导入 MP4，提取对抗回合，查看羽毛球轨迹、落点分区、比分与同步 3D 回放。支持选装 TrackNetV3 和 YOLOv8n-Pose。分析不需要云端 API；仓库不包含视频、分析记录或模型权重。

## 三平台快速开始

使用 64 位 Python 3.10–3.14（推荐 3.12）、支持 H.264/AAC 的浏览器和可写的项目目录。首次执行 `--setup` 创建项目独立的 `.venv`，安装依赖并自动自检；不会安装系统软件或自动下载 AI 权重。安装需要网络或本地 pip 包源。之后日常分析可离线运行。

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

### 自检与迁移

- 自检在临时目录创建带音频的短片，验证 H.264 / AAC 编码和 MP4 解码；对已安装的模型校验 SHA-256 并实际运行一次 CPU 推理。未安装模型不妨碍快速分析和已保存结果回放。
- FFmpeg 按 `SHUTTLE_FFMPEG` 完整路径、`local.json` 的 `ffmpeg`、工具目录、PATH、macOS Homebrew、`imageio-ffmpeg` 的顺序查找。若系统版本缺少 libx264 或 AAC，可另装完整版（`brew install ffmpeg` 或 `sudo apt install ffmpeg`），并显式指定路径。
- 停止服务后，复制 `data/` 和 `models/` 即可迁移比赛及模型。不要复制 `.venv/`、`local.json` 和旧平台二进制文件。已有分析结果无需重新推理。可用 `SHUTTLE_DATA`、`SHUTTLE_MODELS` 指定其他目录；相对路径以仓库根目录为准。
- `SHUTTLE_PYTHON` 指定首次安装使用的 Python 可执行文件；已有 `.venv` 优先。`SHUTTLE_PORT` 指定端口，命令行 `--port` 优先。只提供本机服务，不要直接暴露到公网。
- [三平台测试工作流](.github/workflows/platforms.yml) 在推送和 PR 时测试启动、自检、视频导入、分段读取和两类导出，不依赖私人录像或模型。CI 不验证真实模型或图形界面；硬件加速不在本版本范围内。

## 使用流程

1. 导入固定机位、尽量覆盖完整球场的短片。快速模式用 OpenCV，不需要模型。支持无声视频；时间及帧号对应 30 fps 回放副本。
2. 检查回合边界，可拆分、合并和调整起止。通过「标定球场」依次点击**远左、远右、近右、近左**，用两条底线或前发球线与双打外侧线的四个交点。换机位或换边建议分段导入。
3. 设置初始比分和单双打边线。A 为近场，B 为远场。逐帧核对候选落点及得分；待定不加分，估分并非裁判结论。已确认的场内落点可按分区回看。
4. 可选：用 TrackNet 增强副本保留已校正的区间和比分；标定后点击「分析单打姿态」，通过挥拍列表定位动作。拖动 3D 球场旋转、滚轮缩放。重新标定后需要重新计算姿态。
5. 导出纯对抗 MP4 或含比分、球影与落点的轨迹版。3D 窗口不包含在 MP4 中。「数据 ↓」导出 JSON。分析记录及回放副本保存于 `data/`，不会修改原始视频。

快捷键：空格播放/暂停，左右键逐帧，上下键切换回合，A/D 跳转候选击球，T 切换拖尾，R 循环，Esc 取消标注。

## 可选模型

请先核对对应模型的许可条款。首次使用手动创建对应目录，配置完运行 `--check` 验证。下面命令里的 `python` 指项目的 `.venv/bin/python`（Windows 为 `.venv\Scripts\python.exe`）。若已有 Windows 版的模型文件，可直接复制，不需要再次转换。模型加载前校验 SHA-256；不要用其他权重覆盖同名文件。

### TrackNetV3

从 [ONNX 模型仓库的固定版本](https://huggingface.co/jinergenkai/badminton-analysis-web/tree/515201bcb68baa2ad76bbcf0c1aed59908b8e916) 下载 `tracknet3_fp16.onnx`，放在 `models/source/`。使用虚拟环境的 Python 转换为 OpenCV CPU 兼容图：

```sh
python -m pip install onnx==1.23.2
python -I prepare_model.py models/source/tracknet3_fp16.onnx
```

生成 `models/tracknet3_cpu.onnx` 后刷新页面。参考 [TrackNetV3 原项目](https://github.com/qaz812345/TrackNetV3)。此转换版每次处理 8 帧，使用中值背景、RGB 归一化和零通道填充。未使用 InpaintNet。模型和运动检测互补，候选帧数不是准确率。

### YOLOv8n-Pose

从 [Xenova/yolov8n-pose](https://huggingface.co/Xenova/yolov8n-pose/tree/main/onnx) 下载 `onnx/model.onnx` 至 `models/yolov8n-pose/model.onnx`。模型元数据标注 [AGPL-3.0](https://ultralytics.com/license)。仅支持近远各一人的单打追踪，不支持四人身份识别。

## 项目结构

| 文件 | 职责 |
| --- | --- |
| `server.py` | 本地 HTTP 服务、任务、持久化及导出 |
| `vision.py` | 转码、运动检测、回合切分、标定与三维拟合 |
| `tracknet.py` / `prepare_model.py` | 模型推理、融合及 ONNX 图转换 |
| `players.py` | 运动员追踪、姿态与挥拍估计 |
| `annotated.py` | 带标记的回放视频编码 |
| `web/` | 原生 HTML、CSS、JavaScript 和 Canvas，无构建步骤 |
| `tests/` | 使用合成输入的自动测试，无需私人视频或模型 |

运行测试：`python -I -m unittest discover -s tests -v`。未安装 FFmpeg 时会跳过转码测试。

如使用已有工具目录，可设置 `RALLY_TOOLS`，其下可放 `opencv/` 和 `encoder/ffmpeg`（Windows 为 `ffmpeg.exe`）。可选的 `local.json` 存储本机工具位置及按视频 SHA-256 匹配的标定。该文件、模型、调试素材及比赛数据均由 `.gitignore` 排除。

## 限制

遮挡、邻场干扰、出画和运动模糊可能导致误检。三维位置、身体深度和拍头方向是单目估算，挥拍候选并非动作分类；不能用于精确测速或判线。计分按片段累计，不自动判局。长视频的 CPU 推理可能显著慢于实时播放，建议先试短片。

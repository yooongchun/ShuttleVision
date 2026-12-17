# ShuttleVision · 羽毛球视频复盘

本地导入 MP4，提取对抗回合，查看羽毛球轨迹、落点分区、比分与同步 3D 回放。支持选装 TrackNetV3 和 YOLOv8n-Pose。分析不需要云端 API；仓库不包含视频、分析记录或模型权重。

## 快速开始

使用 Python 3.11+、带 `libx264` 和 AAC 编码器的 FFmpeg，以及现代浏览器。将 `ffmpeg` 放在 PATH 中。Windows 已做本机测试；macOS 和 Ubuntu 的命令为安装指引，尚未实机验证。

**Windows（PowerShell）**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Start.cmd
```

**macOS / Ubuntu**（先分别使用 `brew install ffmpeg` 或 `sudo apt install ffmpeg python3-venv` 安装系统依赖）

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -I server.py
```

浏览器访问 <http://127.0.0.1:8765/>。`--no-browser` 禁止自动打开浏览器，环境变量 `SHUTTLE_PORT` 指定端口。只监听本机回环地址，不要暴露到公网。运行时保持终端开启，按 Ctrl+C 停止。

## 使用流程

1. 导入固定机位、尽量覆盖完整球场的短片。快速模式用 OpenCV，不需要模型。支持无声视频；时间及帧号对应 30 fps 回放副本。
2. 检查回合边界，可拆分、合并和调整起止。通过「标定球场」依次点击**远左、远右、近右、近左**，用两条底线或前发球线与双打外侧线的四个交点。换机位或换边建议分段导入。
3. 设置初始比分和单双打边线。A 为近场，B 为远场。逐帧核对候选落点及得分；待定不加分，估分并非裁判结论。已确认的场内落点可按分区回看。
4. 可选：用 TrackNet 增强副本保留已校正的区间和比分；标定后点击「分析单打姿态」，通过挥拍列表定位动作。拖动 3D 球场旋转、滚轮缩放。重新标定后需要重新计算姿态。
5. 导出纯对抗 MP4 或含比分、球影与落点的轨迹版。3D 窗口不包含在 MP4 中。「数据 ↓」导出 JSON。分析记录及回放副本保存于 `data/`，不会修改原始视频。

快捷键：空格播放/暂停，左右键逐帧，上下键切换回合，A/D 跳转候选击球，T 切换拖尾，R 循环，Esc 取消标注。

## 可选模型

请先核对对应模型的许可条款。以下路径相对于仓库根目录，首次使用手动创建目录。模型加载前校验 SHA-256；不要用其他权重覆盖同名文件。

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

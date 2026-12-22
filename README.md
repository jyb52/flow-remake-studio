# Flow Remake Studio — Google Flow 1:1 短视频复刻工作台

一套专门为 **Google Flow (`flow.google.com`)** 设计的**本地开源 4 步视频复刻可视化工作台**，聚焦「**≤20 秒真人穿搭 / 电商带货短视频 · 人与背景全换 · 1:1 还原运镜与转场**」。

> 为什么不是直接把整条视频塞进 Google Flow？
> 因为包含甩镜、黑屏遮挡、急推变焦等复杂转场的爆款短视频，直接交给任何生成模型一次性重制都极易在转场帧糊脸、丢衣服细节。本工具通过**本地自动拆镜与光流运镜提取 → 首帧人衣景锚定 → Google Flow 单镜头高质量生成 → 本地光流质检与物理级转场/原音轨 1:1 合成**，把成片率与还原度拉到最高，且模块化架构方便你继续二次开发优化。

---

## 一、四步一体化工作流

1. **第 1 步：自动拆镜 + 运镜与转场物理分析（`app/pipeline/step1_analyzer.py`）**
   - 自动提取原视频无损音轨（WAV）与基础参数（分辨率/FPS/总时长）。
   - 结合 HSV 直方图突变、像素差分与黑场谷值自动拆出单镜头（支持灵敏度滑块与手动输入切点时间）。
   - 用稠密光流（Farneback）分解每段镜头的 **水平摇移、垂直俯仰、缩放散度（推/拉）、手持抖动指数与运动速率曲线**。
   - 自动识别镜头接缝处的转场类型（`卡点硬切`、`左/右/上/下甩镜`、`急推/急拉变焦`、`黑屏遮挡`、`闪白变装`、`叠化`），并支持在时间轴上手动微调。
   - 按切点无损切分出每个单镜头视频（`shot_XX.mp4`）以及避开转场模糊帧的干净首/中/尾关键帧。

2. **第 2 步：人景全换首帧锚定（`app/pipeline/step2_prompts.py`）**
   - 集中管理替换素材：`新模特图`、`服装/商品正面图`、`服装背面图`、`细节/Logo特写`、`新背景图`。
   - 为每个镜头自动生成 **Google Flow → Nano Banana 3 / Pro** 专用改帧提示词（中英双语），强约束锁定原帧姿势、站位、景别与机位透视，同时完成换人+穿待卖衣服+换背景。
   - 改好后的首帧（及可选尾帧）传回工作台，进视频前就能肉眼确认衣服版型和图案 100% 准确。

3. **第 3 步：Google Flow 任务包导出与生成回传（`app/pipeline/step2_prompts.py` + `step3_adapter.py`）**
   - 根据每个镜头的运镜复杂度与时长，自动匹配最适合的 **Google Flow** 模式与时长：
     - 运镜/动作复杂：推荐 **Omni Flash 1.2（视频参考/重绘模式）**，建议先 360p 测款满意后再免费升 1080p。
     - 缓慢推拉/定机位：推荐 **Frames to Video（首尾帧模式）**。
   - 一键导出 `*_google_flow_pack.zip`（包含分好目录的原单镜头、原关键帧、替换素材、改后首帧、`FLOW_OPERATIONS_GUIDE.md` 清单与 `flow_tasks.json`）。
   - 在 `flow.google.com` 生成后逐镜回传 MP4，支持同屏原片/生成片对比预览。

4. **第 4 步：自动质检 + 物理级转场复原 + 原音轨无损合成（`app/pipeline/step4_qa.py` + `step4_assembler.py`）**
   - **自动光流质检**：将每个回传片段的光流运动轨迹与原镜头逐段比对，输出 **运镜还原度评分 (0–100)** 与 **首帧服装/色调锚点一致性评分 (0–100)**。
   - **毫秒级 1:1 对齐与物理转场合成**：支持「智能变速踩点对齐」或「精确裁切」，在不改变总时长与音频节拍的前提下，用 OpenCV/FFmpeg 物理合成**方向性运动模糊甩镜（Whip Pan）、径向变焦爆发（Zoom Burst）、黑屏遮挡、闪白变装、叠化**等转场。
   - 自动无损挂回原视频音轨，并同步导出 **「原片（左）vs 复刻（右）」同步对比视频** 方便验收。

---

## 二、下载并在本地电脑运行（Windows / macOS / Linux）

### 1. 下载代码到本地
* **不会用 Git**：点击本 GitHub 仓库页面右上角绿色 **`<> Code`** 按钮 → 点击 **`Download ZIP`** → 解压到本地任意文件夹。
* **使用 Git**：
  ```bash
  git clone https://github.com/jyb52/flow-remake-studio.git
  cd flow-remake-studio
  ```

### 2. 前置环境（仅需安装一次）
* **Python 3.10+**：[python.org/downloads](https://www.python.org/downloads/)（Windows 安装时务必勾选 **`Add Python to PATH`**）
* **FFmpeg**：
  * **Windows**：打开 PowerShell / 终端运行 `winget install Gyan.FFmpeg`（装完重开终端即可）
  * **macOS**：`brew install ffmpeg`
  * **Ubuntu / Debian**：`sudo apt install ffmpeg`

### 3. 一键启动软件
* **Windows 用户**：直接双击文件夹里的 **`start.bat`**，首次运行会自动装依赖并在浏览器自动打开 `http://127.0.0.1:8765`。
* **macOS / Linux 用户**：
  ```bash
  chmod +x start.sh
  ./start.sh
  ```
  首次运行会自动创建虚拟环境、安装依赖，并自动在浏览器打开 `http://127.0.0.1:8765`。

### 手动启动（任意平台）
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload
```

### 4. 可选：启用 Gemini API 引擎（免费层 & 付费层均已适配）
* 在网页右上角点击 **`🔑 Gemini API: 未配置`**，粘贴你的 `GEMINI_API_KEY`（或在环境变量中设置 `export GEMINI_API_KEY=...`），点击 **「保存并检测」** 自动识别免费层 / 付费层额度：
  * **免费层（Free Tier）立即可用**：
    * **🧠 VLM 看图反推分镜动作**（`gemini-3.5-flash`）：逐镜读取原片首/中/尾帧，自动提取景别、手势与转身编舞写入第 2/3 步提示词；
    * **✅ VLM 3 帧穿搭视觉质检**（`gemini-3.5-flash`）：自动抽查生成片段首/中/尾 3 帧，核对纽扣、格纹领、版型与背景光影融合度。
  * **付费层（Paid Tier）全自动一键出片**：
    * **第 2 步**：一键调用 **`gemini-nano-banana-3`** / **`2.1`** 自动改全镜头首帧（内置防原片人脸串脸、按景别自适应背景虚化与跨镜头一致性锚定）；
    * **第 3 步**：一键调用 **`gemini-omni-1.2-flash`**（支持 `360p/720p/1080p/4k`，遇地区编辑限制自动回退 Frames 首尾帧模式）；
    * **第 4 步**：光流运镜评分 + VLM 3 帧质检 + 物理级转场复原与原音轨 1:1 合成。
* *安全提示：`.env` 已被加入 `.gitignore`，切勿将任何 API Key 提交到公开仓库。*

---

## 三、二次开发与开源优化切入点（面向开发者）

项目代码完全模块化，你可以直接替换或升级任意一个环节：

| 模块文件 | 当前默认实现（零 GPU 即可跑） | 推荐的高阶开源优化方向 |
| :--- | :--- | :--- |
| `app/pipeline/step1_analyzer.py` | OpenCV HSV+像素差分拆镜 + Farneback 稠密光流 | 接入 **`TransNetV2`** 提升复杂闪切识别率；将 Farneback 替换为 GPU 版 **`RAFT`** 光流估计 |
| `app/pipeline/step2_prompts.py` | 生成 Nano Banana 3 提示词，手动在 Flow 改首帧 | 接入本地 **`FASHN VTON v1.5`**（2GB 显存无 Mask 换装）+ **`MiniMax-H3-Image`** 或 Flux Kontext 实现全自动换首帧 |
| `app/pipeline/step3_adapter.py` | `GoogleFlowManualAdapter`（任务包导出+回传） | 继承 `VideoGeneratorAdapter` 接入 **官方 Gemini API (`google-genai`)**、**ComfyUI (`Wan-Animate-2` / `SCAIL-2` / `VACE` / `Go-with-the-Flow`)** 或 **WanGP (`MiniMax-H3`)** |
| `app/pipeline/step4_qa.py` | 光流轨迹余弦相似度 + HSV 锚点一致性 | 在 `evaluate_shot_qa(..., vlm_hook=...)` 挂入本地 **`Qwen3-VL`** 或多模态模型，自动检查衣服 Logo/纽扣/版型是否走样，不合格自动重抽 |
| `app/pipeline/step4_assembler.py` | OpenCV 物理转场合成 + FFmpeg 无损混流 | 可扩展 RIFE 光流插帧（让大幅变速更丝滑）、AI 人脸/服装局部超分（Real-ESRGAN / SeedVR） |

---

## 四、运行端到端自动化测试

```bash
.venv/bin/python tests/test_e2e_pipeline.py
```
该测试会自动生成一条 9 秒多镜头竖屏测试视频（含推进、黑屏遮挡、右摇镜、硬切和音轨），完整跑通第 1–4 步全部接口与最终成片/对比片合成验证。

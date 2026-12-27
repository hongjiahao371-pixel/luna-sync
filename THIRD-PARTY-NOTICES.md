# 第三方组件与许可证 / Third-Party Notices

Luna Sync 自身以 MIT License 发布。应用镜像（含应用商店安装包）另外打包了下列开源组件与模型，
它们是各自独立的程序或数据文件，按各自许可证分发；完整许可证原文见各项目主页。

Luna Sync itself is released under the MIT License. The application image (including the store package)
also bundles the open-source components and models listed below. They are separate programs or data
files distributed under their own licenses; see each project page for the full license text.

| 组件 / Component | 版本 / Version | 用途 / Purpose | 许可证 / License | 来源 / Source |
| --- | --- | --- | --- | --- |
| FFmpeg | 6.1.1（Ubuntu 24.04 软件包，`--enable-gpl` 构建） | 缩略图、预览代理、转码、成片封装 / thumbnails, preview proxies, transcoding, muxing | GPL-2.0-or-later | https://ffmpeg.org · 源码 Source: http://archive.ubuntu.com/ubuntu（`ffmpeg` 源码包 / source package） |
| Concat | 0.2.9 | 剪辑与拼接的渲染引擎（独立进程）/ rendering engine for the Edit Studio and joining studio (separate process) | AGPL-3.0-or-later | [对应源码 / Source](https://github.com/jub0t/Concat/tree/v0.2.9) |
| Concat 自带的运行库 / libraries bundled with Concat | — | libav*（FFmpeg 8）、ggml、onnxruntime 等 / libav* (FFmpeg 8), ggml, onnxruntime, etc. | 随上游发行包，含 LGPL-2.1+ / GPL / MIT 组件 / as shipped upstream: LGPL-2.1+ / GPL / MIT components | https://github.com/jub0t/concat（发行页与源码 / releases and source） |
| faster-whisper | 1.2.1 | AI 字幕的语音识别 / speech recognition for AI captions | MIT | https://github.com/SYSTRAN/faster-whisper |
| Whisper `base` 模型（CTranslate2 格式）/ Whisper `base` model (CTranslate2 format) | — | 离线语音识别模型 / offline speech-recognition model | MIT | https://huggingface.co/Systran/faster-whisper-base（权重来自 / weights from https://github.com/openai/whisper，MIT） |
| CTranslate2 | 4.7.1 | 语音识别推理 / speech-recognition inference | MIT | https://github.com/OpenNMT/CTranslate2 |
| PyAV | 15.1.0 | 音频解码（配合 faster-whisper）/ audio decoding | BSD-3-Clause | https://github.com/PyAV-Org/PyAV |
| RobustVideoMatting 模型 `rvm_mobilenetv3.onnx` | — | AI 人像抠像 / AI portrait cut-out | GPL-3.0 | https://github.com/PeterL1n/RobustVideoMatting |
| onnxruntime | 1.32.0 | 抠像模型推理 / cut-out model inference | MIT | https://github.com/microsoft/onnxruntime |
| Flask | 3.0.2 | Web 界面 / web interface | BSD-3-Clause | https://flask.palletsprojects.com |
| Pillow | 10.2.0 | 图像处理 / image processing | HPND | https://python-pillow.org |
| NumPy | 2.5.4 | 数值计算 / numerics | BSD-3-Clause | https://numpy.org |
| huggingface_hub | 0.36.2 | 模型下载 / model download | Apache-2.0 | https://github.com/huggingface/huggingface_hub |
| tokenizers | 0.22.2 | 分词（配合 faster-whisper）/ tokenization | Apache-2.0 | https://github.com/huggingface/tokenizers |
| Vulkan Loader、Mesa（lavapipe）/ Vulkan Loader, Mesa (lavapipe) | Ubuntu 24.04 软件包 / packages | 渲染引擎的无显卡软渲染 / software rendering for the engine when no GPU is present | Apache-2.0、MIT | http://archive.ubuntu.com/ubuntu |

Docker 自部署镜像中的 Concat 许可证和第三方声明位于 `/usr/share/doc/concat/`。
上表涵盖商店版与自部署版，自部署镜像未预装 faster-whisper、Whisper 和人像抠像模型。

The Docker image includes Concat’s license and notices under `/usr/share/doc/concat/`.
The table covers both editions. The self-hosted image omits faster-whisper and the Whisper and portrait cut-out models.

### 字体 / Fonts

剪辑工作台的标题和字幕用到下列开源字体。授权原文随镜像分发，在镜像的 `/usr/share/doc/luna-sync-fonts/`
（仓库 `fonts/LICENSES/`）；字体文件保持上游原样。

The titles and captions of the Edit Studio use the open-source fonts below. License texts ship inside the image
at `/usr/share/doc/luna-sync-fonts/` (`fonts/LICENSES/` in the repository); the font files are unmodified upstream releases.

| 字体 / Font | 版本 / 来源 | 用途 / Purpose | 许可证 / License | 来源 / Source |
| --- | --- | --- | --- | --- |
| 霞鹜文楷 / LXGW WenKai | v1.530 | 楷体 / Kai-style text | SIL OFL 1.1 | https://github.com/lxgw/LxgwWenKai |
| 得意黑 / Smiley Sans | v2.0.1 | 标题字 / display face | SIL OFL 1.1 | https://github.com/atelier-anchor/smiley-sans |
| 马善政毛笔楷书 / Ma Shan Zheng · 站酷庆科黄油体 / ZCOOL QingKe HuangYou · 站酷快乐体 / ZCOOL KuaiLe · 站酷小薇体 / ZCOOL XiaoWei · 钟齐志莽行书 / Zhi Mang Xing · 有字库龙藏体 / Long Cang | Google Fonts 发行版 / Google Fonts release | 花字体 / decorative faces | SIL OFL 1.1 | https://fonts.google.com |
| Noto 彩色表情 / Noto Color Emoji | 2.051（Debian 软件包 `fonts-noto-color-emoji` / Debian package） | 表情符号 / color emoji | SIL OFL 1.1 | https://github.com/googlefonts/noto-emoji |
| 思源黑体简体中文字面，常规、粗体 / Noto Sans CJK SC, Regular and Bold faces | Ubuntu 24.04 软件包 `fonts-noto-cjk` | 所选字体里没有的字由它来画。两张字面是从软件包的集合文件里原样取出来的，内容没有改动 / lends the glyphs a selected font lacks; the two faces are extracted unchanged from the collection file in the package | SIL OFL 1.1 | https://github.com/notofonts/noto-cjk |
| Concat 内嵌的字体 / fonts embedded in Concat（Hanken Grotesk、Inter、Montserrat 等 / etc.） | 随上游发行包 / as shipped upstream | 引擎的默认字体和英文花字体 / the engine's default and display faces | SIL OFL 1.1；Permanent Marker、Kosugi Maru 为 Apache-2.0 / Permanent Marker and Kosugi Maru are Apache-2.0 | https://github.com/jub0t/concat |

其余 Python 依赖与 Ubuntu 基础镜像中的系统程序同样按各自许可证分发，清单可在镜像内用
`pip list` 与 `dpkg -l` 查看。

The remaining Python dependencies and the system programs of the Ubuntu base image are likewise
distributed under their respective licenses; they can be listed inside the image with `pip list` and `dpkg -l`.

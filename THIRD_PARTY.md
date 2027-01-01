# 第三方内容

RawLab Photos 的代码依赖列表保存在 `server/pyproject.toml`、`web/package.json` 和 `desktop/package.json` 中。除此之外，项目还会下载或打包以下第三方模型、工具和地理数据：

| 内容 | 来源 | 许可 | 获取方式 |
| --- | --- | --- | --- |
| 界面组件 shadcn/ui | [shadcn-ui/ui](https://github.com/shadcn-ui/ui) | MIT | 代码放在仓库 `web/src/components/ui/` 中 |
| 指纹算法库 `@noble/hashes`（只用其中的 BLAKE2b） | [paulmillr/noble-hashes](https://github.com/paulmillr/noble-hashes) | MIT | 随界面打包，上传前用来认出库里已有的照片 |
| Barlow Condensed 数字子集字体 `barlow-digits.woff2` | [jpt/barlow](https://github.com/jpt/barlow) | SIL Open Font License 1.1（许可全文见 `web/public/fonts/barlow-OFL.txt`） | 随界面打包在 `web/public/fonts/`，仅在选用“年份标签”主题时按需加载 |
| Inter 数字子集字体 `inter-digits.woff2` | [rsms/inter](https://github.com/rsms/inter) | SIL Open Font License 1.1（许可全文见 `web/public/fonts/inter-OFL.txt`） | 随界面打包在 `web/public/fonts/`，仅在选用“挂历”主题时按需加载 |
| YuNet 找脸模型 `face_detection_yunet_2023mar.onnx` | [opencv/face_detection_yunet](https://huggingface.co/opencv/face_detection_yunet) | MIT | 开启“人物”时下载，不在仓库里 |
| SFace 认脸模型 `face_recognition_sface_2021dec.onnx` | [opencv/face_recognition_sface](https://huggingface.co/opencv/face_recognition_sface) | Apache-2.0 | 开启“人物”时下载，不在仓库里 |
| 中文 CLIP 找图模型压缩版 `model_quantized.onnx` 和词表 | [Xenova/chinese-clip-vit-base-patch16](https://huggingface.co/Xenova/chinese-clip-vit-base-patch16)，转换自 [OFA-Sys/Chinese-CLIP](https://github.com/OFA-Sys/Chinese-CLIP) | Apache-2.0，见官方 [ModelScope 页面](https://www.modelscope.cn/models/iic/multi-modal_clip-vit-base-patch16_zh)，2026 年 12 月 24 日查看，代码部分为 MIT | 开启“用一句话找图”时下载，不在仓库里 |
| 中文 CLIP 找图模型（大） `model.onnx` | [Xenova/chinese-clip-vit-large-patch14](https://huggingface.co/Xenova/chinese-clip-vit-large-patch14)，转换自 [OFA-Sys/Chinese-CLIP](https://github.com/OFA-Sys/Chinese-CLIP) | Apache-2.0，见官方 [ModelScope 页面](https://www.modelscope.cn/models/iic/multi-modal_clip-vit-large-patch14_zh)，2026 年 12 月 24 日查看，代码部分为 MIT | 把找图用的模型改成“更准确”时下载，不在仓库里 |
| `onnxruntime-gpu`、CUDA 运行库和 cuDNN | [PyPI](https://pypi.org/project/onnxruntime-gpu/) | `onnxruntime-gpu` 为 MIT，CUDA 和 cuDNN 为 NVIDIA 的软件许可 | 自己构建显卡版镜像时下载，不随项目分发 |
| exiftool | [exiftool.org](https://exiftool.org)，经 npm 包 `exiftool-vendored` | Artistic 或 GPL，与 Perl 相同 | 随桌面版打包 |
| FFmpeg 9.1（含 `ffmpeg`、`ffprobe`） | [FFmpeg 9.1 源码](https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz)（[ffmpeg.org/download.html](https://ffmpeg.org/download.html)）；macOS 静态构建来自 [Martin Riedl](https://ffmpeg.martin-riedl.de/)（构建脚本见 [git.martin-riedl.de/ffmpeg/build-script](https://git.martin-riedl.de/ffmpeg/build-script)）；Windows 静态构建来自 [GyanD/codexffmpeg 9.1](https://github.com/GyanD/codexffmpeg/releases/tag/9.1)（原站 [gyan.dev/ffmpeg/builds](https://www.gyan.dev/ffmpeg/builds/)，构建说明与脚本见 [GyanD/codexffmpeg](https://github.com/GyanD/codexffmpeg)） | GPL-3.0（完整 GPL 构建，与 RawLab Photos 许可一致；许可全文见随安装包附带的 `LICENSE`） | Docker 镜像通过 Debian 软件源安装；Mac 和 Windows 桌面版随安装包附带 9.1 静态构建（仅含 `ffmpeg` 与 `ffprobe`） |
| Python 运行环境 | [python-build-standalone](https://github.com/astral-sh/python-build-standalone) | PSF 等，具体见各组件 | 随桌面版打包 |
| 地名数据，含省界和主要城市，经简化并调整归属 | [Natural Earth](https://www.naturalearthdata.com) v5.1.2 | 公有领域 | 随服务端附带 |
| 地图底图 `painted-atlas`，含海岸线和插画 | [dancancer/painted-atlas](https://github.com/dancancer/painted-atlas)，海岸线来自 [topojson/world-atlas](https://github.com/topojson/world-atlas) | MIT，海岸线数据为 ISC | 随界面打包 |
| 地图的地形图块，用 `painted-atlas` 从高程、植被和河流湖泊数据渲染 | [dancancer/painted-atlas](https://github.com/dancancer/painted-atlas/releases/tag/relief-v1)，高程来自 [ETOPO 2022](https://doi.org/10.25921/fd45-gt74)，植被、河流和湖泊来自 [Natural Earth](https://www.naturalearthdata.com) v5.1.2 | 高程为 CC0 1.0，不能用于导航；Natural Earth 为公有领域 | 开启“画出地形”时下载，不在仓库里 |
| 地图上的城市和县镇名，挑选了一部分，改过名字、合并过来源 | [GeoNames](https://www.geonames.org) `cities500`，2026 年 6 月 16 日版，经 `painted-atlas` 整理 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | 随界面打包 |

NOAA 建议这样引用高程数据：NOAA National Centers for Environmental Information. 2022: ETOPO 2022 15 Arc-Second Global Relief Model. https://doi.org/10.25921/fd45-gt74

# 第三方内容

程序依赖的库见 `server/pyproject.toml`、`web/package.json`、`desktop/package.json`。另外用到：

| 内容 | 来源 | 许可 | 怎么得到 |
| --- | --- | --- | --- |
| YuNet 找脸模型 `face_detection_yunet_2023mar.onnx` | [opencv/face_detection_yunet](https://huggingface.co/opencv/face_detection_yunet) | MIT | 开启“人物”时下载，不在仓库里 |
| SFace 认脸模型 `face_recognition_sface_2021dec.onnx` | [opencv/face_recognition_sface](https://huggingface.co/opencv/face_recognition_sface) | Apache-2.0 | 同上 |
| 中文 CLIP 找图模型（压缩版）`model_quantized.onnx` 和词表 | [Xenova/chinese-clip-vit-base-patch16](https://huggingface.co/Xenova/chinese-clip-vit-base-patch16)，转换自 [OFA-Sys/Chinese-CLIP](https://github.com/OFA-Sys/Chinese-CLIP) | Apache-2.0，见官方 [ModelScope 页面](https://www.modelscope.cn/models/iic/multi-modal_clip-vit-base-patch16_zh)（2026-12-24 查看）；代码 MIT | 开启“用一句话找图”时下载，不在仓库里 |
| exiftool | [exiftool.org](https://exiftool.org)，经 npm 包 `exiftool-vendored` | Artistic 或 GPL（与 Perl 相同） | 随桌面版打包 |
| Python 运行环境 | [python-build-standalone](https://github.com/astral-sh/python-build-standalone) | PSF 等，见各组件 | 随桌面版打包 |
| 地名数据（省界和城市，经简化并调整归属） | [Natural Earth](https://www.naturalearthdata.com) v5.1.2 | 公有领域 | 随服务端附带 |
| 地图海岸线（world-atlas，数据来自 Natural Earth） | [topojson/world-atlas](https://github.com/topojson/world-atlas) | ISC；数据为公有领域 | 随界面打包 |

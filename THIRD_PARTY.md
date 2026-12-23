# 第三方内容

程序依赖的库见 `server/pyproject.toml`、`web/package.json`、`desktop/package.json`。另外用到：

| 内容 | 来源 | 许可 | 怎么得到 |
| --- | --- | --- | --- |
| YuNet 找脸模型 `face_detection_yunet_2023mar.onnx` | [opencv/face_detection_yunet](https://huggingface.co/opencv/face_detection_yunet) | MIT | 开启“人物”时下载，不在仓库里 |
| SFace 认脸模型 `face_recognition_sface_2021dec.onnx` | [opencv/face_recognition_sface](https://huggingface.co/opencv/face_recognition_sface) | Apache-2.0 | 同上 |
| 地图海岸线（world-atlas，数据来自 Natural Earth） | [topojson/world-atlas](https://github.com/topojson/world-atlas) | ISC；数据为公有领域 | 随界面打包 |

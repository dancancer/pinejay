<img src="web/public/icon-256.png" width="96" alt="">

# Pinejay / 松鸦

[English](README.en.md)

松鸦是开源免费的照片管理软件，可以装在自己的电脑或 NAS 上。它直接读取你原有的文件夹，不移动照片，也不改动原片。自带的功能都在你的设备上运行，不上传照片。

![按日期排列的照片](docs/images/wall.webp)

| 搜索“倒映在水里的古建筑” | 按时间和地点分出的旅行 |
| --- | --- |
| ![搜索结果](docs/images/search.webp) | ![旅行](docs/images/trips.webp) |
| **在地图上按地点查看照片** | **查看单张照片和拍摄信息** |
| ![地图](docs/images/map.webp) | ![看大图](docs/images/photo.webp) |

- 搜索时可以用一句话描述画面，也能按日期、地点、人物或相机来找。搜索用的模型在你的设备上运行，目前英文句子的效果不如中文。
- 同一次旅行、同一个人的照片会自动分到一起，连拍和重复的照片只显示一张。筛选条件可以存成自动相册，以后符合条件的新照片会自动加进去。
- 同一张照片的 RAW 和相机直出的 JPEG 合并显示为一张。配合 [RawLab](https://github.com/dancancer/RawLab) 可以自动调整亮度和颜色，随时能换回原片。
- 地图和地名随软件附带，看地图时不访问外部网站。
- Mac 和 Windows 有桌面版。也可以用 Docker 装在 NAS 上，家里人用浏览器打开就能看。

松鸦还在早期开发，没有正式发布。

[使用说明](docs/guide.md) · [开发与运行](docs/development.md) · [接口](docs/api.md) · [用到的第三方软件和数据](THIRD_PARTY.md)

松鸦使用 [GPL-3.0](LICENSE) 协议开源。截图里的照片只用于展示软件界面，不在此协议之内。

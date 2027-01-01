# 安装和迁移

尚无已发布的安装包。Mac 和 Windows 安装包按 [开发和运行](development.md) 的步骤自行打包，NAS 版使用仓库中的 Docker 配置从源码构建。

## Mac

### 要求

- macOS 15 或更高版本
- Intel 芯片 Mac 可运行，不支持“用一句话找图”

### 安装步骤

1. 打开 `.dmg` 安装包，把 RawLab Photos 拖进“应用程序”文件夹。
2. 首次启动如果被系统拦截，打开“系统设置 -> 隐私与安全性”。
3. 滑到页面下方点击【仍要打开】，之后可以直接启动。

数据目录默认保存在 `~/Library/Application Support/Pinejay`（沿用改名前的名字）。

## Windows

### 要求

- 64 位 Windows 10 或 Windows 11

### 安装步骤

1. 运行安装程序并选择安装目录，不用管理员权限。
2. 首次启动如果提示“Windows 已保护你的电脑”，点击“更多信息”。
3. 点击【仍要运行】，之后可以直接启动。

数据目录默认保存在 `%LOCALAPPDATA%\Pinejay`（沿用改名前的名字）。

## NAS（Docker）

### 要求

- 支持 Docker Compose
- 照片较多时建议可用内存大于 4 GB

### 启动步骤

1. 进入 Docker 目录并复制配置模板。

```sh
cd deploy/docker
cp .env.example .env
mkdir -p data
```

2. 按下表填写 `.env`，构建并启动容器。

```sh
docker compose up -d --build
```

3. 在电脑或手机浏览器打开 `http://NAS地址:8686`，输入密码登录。

### 配置项

| 名称 | 说明 | 默认值 |
| --- | --- | --- |
| `PINEJAY_PASSWORD` | 网页登录密码，至少 8 个字符 | 无（必填） |
| `PHOTOS_DIR` | 照片目录路径，容器内只读挂载到 `/photos` | `/path/to/photos`（要修改） |
| `DATA_DIR` | 数据库、小图和每日备份目录 | `./data` |
| `INBOX_DIR` | 从手机传来的照片放在哪，见下面的“从手机传照片”（按需添加） | 空 |
| `PUID` | 运行容器的用户 ID，要能读照片、写数据目录（终端运行 `id` 查看） | `1000` |
| `PGID` | 运行容器的组 ID（终端运行 `id` 查看） | `1000` |
| `TZ` | 无时区信息照片采用的时区，中国一般设为 `Asia/Shanghai` | `UTC` |
| `PINEJAY_ALLOWED_HOSTS` | 自有访问域名，多个用英文逗号隔开（模板未包含，按需添加） | 空 |
| `PINEJAY_PUBLISH_PORT` | 宿主机对外映射端口（模板未包含，按需添加） | `8686` |

> [!WARNING]
> `DATA_DIR` 必须放在 NAS 本机硬盘上，不要放在网络共享目录，因为 SQLite 在网络盘上的文件锁不可靠。不要把 8686 端口直接开放到公网，外网查看照片请先通过 VPN 连回家庭网络。

### 从手机传照片

照片目录是只读的，要另外准备一个能写的文件夹：

1. 新建一个空文件夹，归运行容器的用户（`PUID` 和 `PGID`）所有。不要建在 `PHOTOS_DIR` 里面，否则同一张照片会收录两遍。

```sh
mkdir -p /path/to/inbox
```

2. 在 `.env` 里写上 `INBOX_DIR=/path/to/inbox`，再把 `compose.yaml` 里 `${INBOX_DIR}:/inbox` 那一行开头的 `# ` 去掉。
3. 运行 `docker compose up -d`，然后到“设置 -> 照片文件夹 -> 从手机传照片”选 `/inbox`。

提示不能存照片时，检查这个文件夹的所有者，以及挂载那一行末尾有没有多写 `:ro`。

### 用显卡分析画面

“用一句话找图”选“更准确”的模型时，可以用 NVIDIA 显卡来分析画面。在一块 Tesla T10 上试过，比 8 线程的处理器快十倍左右。其他功能用不到显卡，不装显卡版也照常使用。

要求：

- 64 位 Intel 或 AMD 处理器的机器，显卡空闲显存大于 3 GB
- 装好 NVIDIA 显卡驱动和 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)，运行 `nvidia-smi` 能看到显卡

1. 在 `deploy/docker/.env` 里加一行：

```sh
COMPOSE_FILE=compose.yaml:compose.gpu.yaml
```

2. 重新构建并启动。第一次会多下载约 2 GB，建好的镜像约 4.2 GB，普通版约 1.1 GB。

```sh
docker compose up -d --build
```

以后更新和改配置仍用这条命令。想换回普通版，删掉 `.env` 里那一行再运行一次。

3. 到“设置 -> AI 功能”，展开【更多选项】，把“找图用的模型”改成“更准确”。

开始分析后，设置里会写明用的是显卡还是处理器；显卡用不了时会自动改用处理器，并说明原因。

### 用显卡生成小视频（可选）

“生成能流畅播放的小视频”会先用显卡试一小段，能用就用显卡，不能用自动改用处理器（只用少量线程、低优先级，不会让看照片变卡）。Mac 桌面版直接用系统的 VideoToolbox，不用设置。Docker 里要把显卡交给容器，并且镜像里的 ffmpeg 要支持对应的编码器：

- **Intel / AMD 核显（VAAPI）**：先在宿主机运行 `stat -c '%g' /dev/dri/renderD128` 查到渲染组编号，写入 `deploy/docker/.env`（例如 `RENDER_GID=109`），再在 `.env` 里加上 `COMPOSE_FILE=compose.yaml:compose.vaapi.yaml`，执行 `docker compose up -d --build`。构建时会在镜像里安装 VAAPI 驱动，并把 `/dev/dri` 和对应渲染组交给容器（默认镜像不受影响）。
- **NVIDIA**：按上一节装好 NVIDIA Container Toolkit，在 `deploy/docker/.env` 里使用 `COMPOSE_FILE=compose.yaml:compose.gpu.yaml` 并执行 `docker compose up -d --build`（配置里已开启 `NVIDIA_DRIVER_CAPABILITIES=compute,utility,video` 以开放视频编码能力）。显卡驱动要 530.41 或更新的版本，可以用 `nvidia-smi` 查看。

> [!NOTE]
> NVIDIA 在一块 Tesla T10 上试过，核显还没有在真机上试过。显卡试用失败时，日志里会写明原因并自动退回处理器。

不给显卡也能用，只是慢一些：在一台 M 系列 Mac 上，一段 4K 60 帧 30 秒的视频用显卡约 7 秒，只用处理器（3 个线程）约 36 秒；NAS 的处理器通常更慢。

### 把修图交给另一台机器

NAS 的处理器一般较慢，自动修图可以交给家里性能更好的 Linux 机器。NAS 只把照片的位置和指纹发过去，那台机器自己读照片，修好后把参数和预览图发回来，自己不留东西。

那台机器要能读到同样的照片目录，装好 Docker。修图用的是已发布的 Linux 版 RawLab，建议 0.20.0 或更新的版本。

1. 从 [RawLab 的发布页](https://github.com/dancancer/RawLab/releases)下载 `RawLab-Linux-版本号-x86_64.AppImage`，在它所在的文件夹里解开：

   ```bash
   chmod +x RawLab-Linux-*.AppImage
   ./RawLab-Linux-*.AppImage --appimage-extract
   ```

   会得到一个 `squashfs-root` 文件夹，要整个留着。
2. 取得和 RawLab Photos 同一版本的代码，进入 `deploy/docker`，新建 `adjust.env` 并填写：

   ```
   PINEJAY_ADJUST_KEY=自己定的密钥，至少 16 个字符
   PHOTOS_DIR=照片目录
   RAWLAB_DIR=squashfs-root 的完整路径
   ```

   默认用编号 1000 的用户读照片，读不到时加上 `PUID` 和 `PGID`。
3. 启动服务：`docker compose --env-file adjust.env -f adjust-service.yaml up -d --build`。
4. 在 RawLab Photos 的“设置 -> AI 功能 -> 交给另一台机器修”填写 `http://那台机器的地址:8690` 和密钥。

`PHOTOS_DIR` 要对应 RawLab Photos 里添加的那个照片文件夹，里面的相对位置要一样。添加了几个照片文件夹时，在 `adjust-service.yaml` 里多挂几个目录，每个写一次 `--photos`。有几台机器时，每台都这样装，密钥设成一样的，地址都填进去，用空格隔开；谁空就派给谁，其中一台关机时由其余的接着修。服务没有加密，只在家里的网络里用，不要开放到公网。

不想用 Docker 时，系统是 Ubuntu 24.04、Debian 13 或更新的，可以装好 [uv](https://docs.astral.sh/uv/)，在代码的 `server` 目录直接启动：

```bash
export PINEJAY_ADJUST_KEY=自己定的密钥
export PINEJAY_RAWLAB=/完整路径/squashfs-root/usr/bin/sony2fuji
uv run --no-dev pinejay adjust-service --host 0.0.0.0 --photos 照片目录 --parallel 2
```

## 升级说明

- 本版本会将 `library.db` 升级到版本 11、`user.db` 升级到版本 9，并在后台自动把旧版 `previews/` 目录里的 JPEG 预览迁入单个 `previews.db` 文件（每张核对无误后才删除旧文件）。升级期间照片照常可看，已有的星标、相册、人脸与模型结果都会保留；原来的家人密码升级后会变成“家人”角色，需要重新登录一次。
- **本次升级不可原地降级**：`library.db` 和 `user.db` 两个数据库都不能退回旧版，即使删掉 `library.db` 也退不回去（旧版本打不开新版本的 `user.db`），而且旧 `previews/` 迁走删掉后，未连接的离线硬盘照片也无法在旧版继续显示缩略图。如需保留回退余地，升级前请先退出 RawLab Photos（或停掉容器），备份整个数据目录或给磁盘做快照，要退回时用升级前备份的整个数据目录还原。
- 升级后会在后台给照片另做一档 4K 预览，4K 屏幕上全屏看大图时一点对一点，不再发虚；自动修过的照片会按存着的参数重新出图。平均一张约 0.4 MB，几万张照片要多占几十 GB；数据目录所在的硬盘剩余不到 5 GB 时会先停下。
- 修图服务和 RawLab Photos 要一起更新到同一版，版本不一样时会停下来等，不会出错。
- `previews.db` 不在每日备份里，如果空间紧张或文件损坏可以直接删掉，重启后在线文件夹的预览会自动补齐（离线硬盘重新连接后再补）。

## 换电脑

1. 完全退出 RawLab Photos，NAS 版先停止容器。
2. 把整个数据目录原样复制到新电脑或新硬盘的对应位置，照片文件夹另行复制。
3. 打开 RawLab Photos，如果照片路径变了，在“设置 -> 照片文件夹”重新添加。

内容未变的照片会自动恢复原来的星标、相册、人名和手动修改的信息。

## 卸载

卸载软件不会删除照片原文件，也不会删除数据目录。不需要保留星标、相册和小图时，手动删掉对应的数据目录。

> [!WARNING]
> RawLab Photos 的备份只包含星标、相册、人名等用户数据，不包含照片原文件。照片请自己另外备份。

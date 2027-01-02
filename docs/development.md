# 开发和运行

怎么用见 [使用说明](guide.md)。

目录分为：`server/` 服务端（Python）、`web/` 界面（React + TypeScript）、`desktop/` 桌面外壳（Electron）、`deploy/docker/` NAS 部署。

## 分支

按 gitflow 开发：

| 分支 | 用途 | 从哪里开 | 合回哪里 |
| --- | --- | --- | --- |
| `main` | 已发布的版本，每次发布打标签 `v版本号` | | |
| `development` | 下一版的开发 | | |
| `feature/名称` | 一项功能或修复 | `development` | `development` |
| `release/版本号` | 发布前的收尾，只修问题，不加新功能 | `development` | `main` 和 `development` |
| `hotfix/名称` | 已发布版本的紧急修复 | `main` | `main` 和 `development`，有进行中的 `release/` 时也合进去 |

- 不直接往 `main` 和 `development` 上提交。提合并请求时，目标选 `development`。
- 用 `git merge --no-ff` 合并，合完删掉分支。
- 合进 `development` 之前，改到的部分测试要全部通过，命令见下面各节。
- 版本号要一起改：`server/pyproject.toml`、`server/pinejay/__init__.py`、`web/package.json`、`desktop/package.json`，再更新对应的锁文件。

## 服务端

需要 [uv](https://docs.astral.sh/uv/)，以下在 `server/` 里执行。

```sh
uv sync                                  # 安装依赖
uv run pytest -n auto                    # 运行测试
uv run python bench/bench_api.py         # 用合成的 10 万张实测接口耗时
```

卡着具体耗时的测试标了 `timing`，本机默认照跑；推送到 GitHub 后由 `.github/workflows/test.yml` 在 Linux、macOS、Windows 上自动跑全套测试并用 `-m "not timing"` 跳过这类耗时门槛。

本机启动（不用密码，按提示打开带令牌的链接）：

```sh
uv run pinejay serve
```

局域网其他设备访问（要先设密码，否则拒绝启动）：

```sh
uv run pinejay set-password
uv run pinejay serve --host 0.0.0.0 --port 8686
```

其他命令：`add-folder 路径`、`scan`（前台整理一轮）、`backup`、`restore 备份文件`（先停止服务）；`--data-dir` 写在子命令前面。

### 可选部分

| 功能 | 需要 | 没有时 |
| --- | --- | --- |
| 读全相机参数 | 系统里装有 `exiftool` | 用自带的读法；CR3、RAF 等读不出参数，部分镜头名缺失。以后装上会自动重读 |
| 收录视频与抽封面 | 从源码运行时系统里装有 `ffmpeg` 和 `ffprobe`（桌面安装包与 Docker 镜像已自带） | 只收录照片并在文件夹状态里提示未收录的视频数，装好后重新扫描即自动收录 |
| 用一句话找图、找相似 | 在设置里开启，首次会下载约 191 MB 的模型，选“更准确”的约 1.6 GB；Intel 芯片的 Mac 上没有 | 接口返回 `semantic_unavailable`，其余照常 |
| 照片描述和标签、推测地点 | 任一兼容 OpenAI 接口的视觉模型，在设置里填写 | 没有描述和标签，其余照常 |
| 坐标换成地名 | 附带到省和主要城市。想要更细的，自己放 `数据目录/geo/places.geojson`，格式见 `pinejay/places.py`；只放想细分的地区就行，其余仍用附带的 | 用附带的 |

### 附带的地名数据

`server/pinejay/data/places.json.gz` 由 `tools/places/build.py` 生成，用法见文件开头。与中国有关的归属一律按中国的口径；其他国家之间有争议的地方只写地区名，不写国家。改动归属后需重新生成，并运行 `tests/test_trips.py`。

### 环境变量

| 名称 | 说明 |
| --- | --- |
| `PINEJAY_DATA_DIR` | 数据目录 |
| `PINEJAY_HOST` / `PINEJAY_PORT` | 监听地址和端口，默认 `127.0.0.1:8686` |
| `PINEJAY_PASSWORD` / `PINEJAY_PASSWORD_FILE` | 登录密码；和已保存的不同时更新，并让所有设备重新登录 |
| `PINEJAY_FOLDERS` | 首次启动时添加的照片文件夹，用系统的路径分隔符隔开 |
| `PINEJAY_ALLOWED_HOSTS` | 允许用来访问的域名，逗号分隔 |
| `PINEJAY_WEB_DIR` | 界面文件目录，默认仓库的 `web/dist`；没有时显示占位页 |
| `PINEJAY_EXIFTOOL` | `exiftool` 的路径 |
| `PINEJAY_FFMPEG` / `PINEJAY_FFPROBE` | `ffmpeg` 与 `ffprobe` 的路径（桌面版由外壳自动传入安装包内附带的那份） |
| `PINEJAY_MODEL_URL` | 人物和找图模型的下载地址模板，可用 `{repo}` `{revision}` `{path}` `{name}`。不设时先连 `huggingface.co`，不行再连镜像 `hf-mirror.com`，下载后都核对校验值；也可把文件直接放进数据目录的 `models/`，文件名和校验值见 `pinejay/people.py`、`pinejay/embed.py`。找图模型第一次用时会拆成看图、读字两个文件，原文件随后删掉 |
| `PINEJAY_RELIEF_URL` | 地形图块包的完整下载地址，设了就只用它。不设时先连 GitHub，不行再连镜像站 `gh-proxy.com` 和 `ghproxy.net`，下载后都核对校验值，见 `pinejay/relief.py` |
| `PINEJAY_RAWLAB` | RawLab 命令行程序 `sony2fuji` 的路径。支持 `--auto-adjust` 的用来自动修图，支持 `--recipe` 导出的用来下载自动修好的全尺寸图 |
| `PINEJAY_ADJUST_KEY` | `pinejay adjust-service` 的密钥，至少 16 个字符。只有当修图服务运行时要设 |
| `PINEJAY_WORKERS` | 生成预览的进程数 |

### 数据目录

| 文件 | 内容 | 能不能删 |
| --- | --- | --- |
| `user.db` | 照片文件夹、星标、相册、手动修正、设置、登录信息 | 不能，这是用户自己的数据 |
| `backups/` | `user.db` 每天一份备份，保留最近 14 份 | 不建议 |
| `library.db` | 文件清单、拍摄参数、模型的描述和标签 | 能，会自动重建；但模型看过的要重新看一遍 |
| `models/` | 下载的人物和找图模型 | 能，找图模型会自动重新下载，下好之前不能按画面找图；人物模型等有新照片时再下载。换找图模型并全部分析完以后，不再用的那个可以删掉：“标准”是 `chinese-clip-vit-b16-q8.*`，“更准确”是 `chinese-clip-vit-l14.*` |
| `previews.db` | 预览图（320 WebP、480 WebP、1600 AVIF，够大的照片另有给 4K 屏幕的 AVIF），按内容指纹和种类存放，不进每日备份；升级时旧版 `previews/` 会在后台自动迁入 | 能，删掉后重启会自动重新生成（离线硬盘需重新连接） |
| `relief/` | 地图的地形图块，开启“画出地形”时下载，也可以自己画好放进来，见下面“界面”一节 | 能，“画出地形”开着时会重新下载 |

> [!IMPORTANT]
> 升级到本版本后，`library.db` 会自动升级到版本 11、`user.db` 会自动升级到版本 9，后台会逐步把旧版 `previews/` 迁入 `previews.db` 并删除旧 JPEG，原来的家人密码升级后会变成“家人”角色并需要重新登录一次。**不支持原地降级回旧版本**：`library.db` 和 `user.db` 两个都不能退回旧版，即使删掉 `library.db` 也退不回去（旧版本会因 `user.db` 版本过高拒绝启动，且已迁走的离线硬盘预览无法在旧版继续显示）。要退回旧版必须使用升级前备份的整个数据目录（或磁盘快照）。

- 星标和相册按“内容指纹，加上最后见到的位置”认照片，规则见 `pinejay/userdata.py`。
- 文件既改了内容又换了位置时认不出来。
- “用一句话找图”的两个模型列在 `pinejay/embed.py` 的 `MODELS`。换掉其中一个后，在 `server/` 里重跑 `uv run python ../tools/search/common.py 数据目录 standard`（或 `accurate`），再拿真实照片重新量 `floor` 和 `share`。
- 换模型期间两个模型的结果都存着，搜索用 `state` 表里 `embed_model` 记的那个。新模型能搜到的照片不比旧的少时改用新的，全部照片看完再删掉旧的。
- 换到一半又改回来的，没看完的那份结果留着，下次接着看。

### 反向代理

- 代理要原样传递 `Host`（Nginx 加 `proxy_set_header Host $http_host;`），否则修改类请求会因来源不符被拒绝。
- 要从手机传照片时，Nginx 还要加 `client_max_body_size 8g;`（默认只让传 1 MB）和 `proxy_request_buffering off;`（不先把整个文件存到代理那里）。
- 登录失败限速按连接来源计算，经过代理时所有人共用一个计数。

## 界面

在 `web/` 里执行；桌面版、NAS 版和手机浏览器共用这一套 React + TypeScript 界面。

```sh
cd web
npm install
npm run build      # 输出到 web/dist，服务端会自动用上
npm test           # 排版和数据源
npm run e2e        # 合成照片 + 真实服务端 + 本机 Chrome 走一遍主要操作
npm run dev        # 边改边看，接口转给 127.0.0.1:8686（用 PINEJAY_SERVER 改）
```

- 照片墙只画屏幕附近的行，月份滚到才取（`src/lib/layout.ts`、`src/lib/source.ts`）。
- 界面控件使用 shadcn/ui（放在 `src/components/ui/`），需要新组件时在 `web/` 里运行 `npx shadcn@latest add 组件名`。
- 文字全部写在 `src/i18n.ts`，中英文各一份，缺一条编译就会报错。
- 地图底图来自 [painted-atlas](https://github.com/dancancer/painted-atlas)，海岸线、城市名和插画都打包进界面，不访问任何外部网站。改地名和插画要到那个仓库去改，再在 `web/` 里运行 `npm update painted-atlas`（需要 git）。
- 地形是可选的，默认不下载。开启“画出地形”后，`pinejay/relief.py` 下载一包 0～5 级的图块，解开放进 `数据目录/relief`。
- 想画得更细，可以用 painted-atlas 自己画，放进 `数据目录/relief/light` 和 `数据目录/relief/dark`，刷新地图就会显示，不用打开开关，也不会被下载的盖掉。两种主题要画到同一级，文件夹不能是软链接。换掉旧图块后，浏览器最多过一天才会用上新的。
- 外观约定见 [`DESIGN.md`](../DESIGN.md)。

## 桌面版

需要 Node.js 和 uv，在 `desktop/` 里执行。

```sh
cd desktop
npm install
npm start          # 自动启动服务端并打开窗口
npm test           # 子进程的启动和关闭
npm run smoke      # 用真的 Electron 走一遍，窗口不显示
```

打安装包（先在 `web/` 里执行 `npm run build`）：

```sh
npm run dist       # 输出安装包到 desktop/dist；只要应用本身用 npm run bundle && npm run pack
```

- 开发模式下外壳用 `uv run` 运行仓库里的服务端，令牌从子进程标准输出读取。
- 关掉子进程标准输入后服务端会收尾退出，外壳崩溃时同样会退出。
- `npm run bundle` 把独立的 Python、依赖、界面文件、`exiftool` 和 `ffmpeg`/`ffprobe` 放进 `desktop/build/server`，再由 `electron-builder` 装进应用，用户不用另装组件；只能给当前系统和芯片打包。
- 应用签名后里面的文件不能再变，所以 Python 文件预先编译好，运行时不写缓存。
- 安装包没有正式代码签名，也没有自动更新；首次打开放行方法见 [安装和迁移](install.md)。
- Windows 安装包要在 Windows 上打包，步骤相同，依赖 Node.js 和 uv。
- Windows 上开着的文件不能删除、改名或覆盖；桌面模式启动时要收走连着外壳的标准输入管道（`__main__.py` 的 `_own_stdin`），否则子进程会卡住。
- 服务端测试在 Windows 上也要全部通过。

## Docker（NAS 版）

部署和 `.env` 参数见 [安装和迁移](install.md#nasdocker)，镜像构建时会一并构建界面。

```sh
docker build -f deploy/docker/Dockerfile -t pinejay .
```

显卡版加上 `--build-arg GPU=1`，只能给 64 位 Intel 或 AMD 处理器的机器构建：

- 用 `pyproject.toml` 里的 `gpu` 这组依赖换掉 `onnxruntime`，普通镜像、ARM 机器和桌面版不受影响。
- 只有“更准确”的模型看图时用显卡，读搜索的句子和“标准”模型都用处理器。
- 显卡中途出错时丢掉出错的会话，用处理器接着看，10 分钟后再试显卡。
- 显存最多用 2.5 GB。看完以后会还掉大部分，剩下的一小部分到程序退出才还。
- `onnxruntime-gpu` 和 cuDNN 的版本是固定的，再新的不支持 Tesla P4、GTX 10 系这一代显卡。

## MCP

- AI 助手通过 `/mcp`（streamable HTTP）只读查询照片。
- 先在界面或用 `POST /api/v1/tokens` 创建令牌，再作为 `Authorization: Bearer 令牌` 请求头填进助手配置。

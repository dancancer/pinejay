# 开发与运行

怎么用见 [使用说明](guide.md)。

目录：`server/` 服务端（Python），`web/` 界面，`desktop/` 桌面外壳（Electron），`deploy/docker/` NAS 部署。

## 服务端

需要 [uv](https://docs.astral.sh/uv/)。以下命令都在 `server/` 里执行。

```sh
uv sync                                  # 安装依赖
uv run pytest -n auto                    # 测试
uv run python bench/bench_api.py         # 用合成的 10 万张实测接口耗时
```

本机使用，不用密码，启动后按提示打开带令牌的链接：

```sh
uv run pinejay serve
```

让家里其他设备访问，必须先设密码，否则拒绝启动：

```sh
uv run pinejay set-password
uv run pinejay serve --host 0.0.0.0 --port 8686
```

其他命令：`add-folder 路径`、`scan`（前台整理一轮）、`backup`、`restore 备份文件`（先停止服务）。`--data-dir` 写在子命令前面。

### 可选部分

| 功能 | 需要 | 没有时 |
| --- | --- | --- |
| 读全相机参数 | 系统里装有 `exiftool` | 用自带的读法；CR3、RAF 等读不出参数，部分镜头名缺失。以后装上会自动重读 |
| 用一句话找图、找相似 | 在设置里开启，首次会下载约 191 MB 的模型；Intel 芯片的 Mac 上没有 | 接口返回 `semantic_unavailable`，其余照常 |
| 照片描述和标签、推测地点 | 任一兼容 OpenAI 接口的视觉模型，在设置里填写 | 没有描述和标签，其余照常 |
| 坐标换成地名 | 附带到省和主要城市。想要更细的，自己放 `数据目录/geo/places.geojson`，格式见 `pinejay/places.py` | 用附带的 |

### 附带的地名数据

`server/pinejay/data/places.json.gz` 由 `tools/places/build.py` 生成，用法见文件开头。与中国有关的归属一律按中国的口径；其他国家之间有争议的地方只写地区名，不写国家。改动归属后要重新生成，并跑 `tests/test_trips.py`。

### 环境变量

| 名称 | 说明 |
| --- | --- |
| `PINEJAY_DATA_DIR` | 数据目录 |
| `PINEJAY_HOST` / `PINEJAY_PORT` | 监听地址和端口，默认 `127.0.0.1:8686` |
| `PINEJAY_PASSWORD` / `PINEJAY_PASSWORD_FILE` | 登录密码；与已保存的不同时更新，并让所有设备重新登录 |
| `PINEJAY_FOLDERS` | 首次启动时添加的照片文件夹，用系统的路径分隔符隔开 |
| `PINEJAY_ALLOWED_HOSTS` | 允许用来访问的域名，逗号分隔 |
| `PINEJAY_WEB_DIR` | 界面文件目录，默认仓库的 `web/dist`；没有时显示占位页 |
| `PINEJAY_EXIFTOOL` | exiftool 的路径 |
| `PINEJAY_MODEL_URL` | 人物和找图模型的下载地址模板，可用 `{repo}` `{revision}` `{path}` `{name}`。不设时先连 huggingface.co，不行再连镜像 hf-mirror.com，下载后都核对校验值。也可以把文件直接放进数据目录的 `models/`，文件名和校验值见 `pinejay/people.py`、`pinejay/embed.py` |
| `PINEJAY_RAWLAB` | RawLab 命令行程序 `sony2fuji` 的路径，自动修图用；要支持 `--auto-adjust` |
| `PINEJAY_WORKERS` | 生成预览的进程数 |

### 数据目录

| 文件 | 内容 | 能不能删 |
| --- | --- | --- |
| `user.db` | 照片文件夹、星标、相册、手动修正、设置、登录信息 | 不能，这是用户自己的数据 |
| `backups/` | `user.db` 每天一份备份，保留最近 14 份 | 不建议 |
| `library.db` | 文件清单、拍摄参数、模型的描述和标签 | 能，会自动重建；但模型看过的要重新看一遍 |
| `previews/` | 小图和预览图，按内容指纹存放 | 能，会自动重新生成 |

星标和相册按“内容指纹，加上最后见到的位置”认照片，规则写在 `pinejay/userdata.py`。文件**同时**改了内容又换了位置时认不出来。

### 反向代理

代理要原样传递 `Host`，否则修改类请求会因来源不符被拒绝（Nginx 加 `proxy_set_header Host $http_host;`）。登录失败限速按连接来源计算，经过代理时所有人共用一个计数。

## 界面

React + TypeScript，`web/` 里执行。桌面版、NAS 版和手机浏览器用同一套。

```sh
npm install
npm run build      # 输出到 web/dist，服务端会自动用上
npm test           # 排版和数据源
npm run e2e        # 合成照片 + 真实服务端 + 本机 Chrome 走一遍主要操作
npm run dev        # 边改边看，接口转给 127.0.0.1:8686（用 PINEJAY_SERVER 改）
```

照片墙只画屏幕附近的行，月份滚到才取（`src/lib/layout.ts`、`src/lib/source.ts`）。文字都在 `src/i18n.ts`，中英文各一份，缺一条编译就会报错。地图底图是随程序自带的海岸线，不访问任何网站。外观约定见根目录 `DESIGN.md`。

## 桌面版

需要 Node.js 和 uv。

```sh
cd desktop
npm install
npm start          # 自动启动服务端并打开窗口
npm test           # 子进程的启动与关闭
npm run smoke      # 用真的 Electron 走一遍，窗口不显示
```

开发模式下外壳用 `uv run` 运行仓库里的服务端，令牌从子进程的标准输出读取；关掉子进程的标准输入，服务端就会收尾退出，外壳崩溃时也一样。

做安装包（先在 `web/` 里 `npm run build`）：

```sh
npm run dist        # 出安装包到 desktop/dist；只要应用本身用 npm run bundle && npm run pack
```

`npm run bundle` 把独立的 Python、依赖、界面文件和 exiftool 放进 `desktop/build/server`，再由 electron-builder 装进应用，用户不用另装任何东西。只能给当前系统和芯片打包。应用里的文件签名后不能再变，所以 Python 文件预先编译好，运行时不写缓存。

安装包都没有正式签名，用户第一次打开时系统会拦一次，放行办法写在 [使用说明](guide.md) 里。还没有做自动更新。

Windows 的安装包要在 Windows 上做，步骤相同，需要 Node.js 和 uv。在 Windows 上改服务端要注意：开着的文件不能删除、改名或覆盖；子进程会继承标准输入，所以桌面模式启动时就把连着外壳的管道收走（`__main__.py` 的 `_own_stdin`），否则子进程会一直卡住。服务端测试在 Windows 上也要能全部通过。

## Docker（NAS 版）

```sh
cd deploy/docker
cp .env.example .env     # 填写密码和照片目录
mkdir -p data
docker compose up -d --build
```

照片目录只读挂载，数据目录单独挂载。打开 `http://NAS地址:8686` 登录。镜像构建时会一并构建界面。

## MCP

AI 助手可以通过 `/mcp`（streamable HTTP）查询照片，只读。先在界面或用 `POST /api/v1/tokens` 创建令牌，再作为 `Authorization: Bearer 令牌` 请求头填进助手的配置。

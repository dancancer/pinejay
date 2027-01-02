# RawLab Photos API v1

所有接口都在 `/api/v1` 路径下，请求和响应体都使用 UTF-8 编码的 JSON。网页界面、桌面版和后续手机 App 共用这一套接口。小版本更新只会新增字段，不会修改或删除已有字段。需要做不兼容改动时，会另开 `/api/v2`。

当请求头带有 `Accept-Encoding: gzip` 且 JSON 响应体不小于 500 字节时，服务端自动启用 gzip 压缩并返回 `Vary: Accept-Encoding`；图片接口以及登录、改密码、角色、令牌相关接口（`/session`、`/password`、`/roles`、`/tokens`、`/open`）从不压缩。

## 身份验证和会话

服务端支持两种登录模式，客户端可以通过 `GET /session` 查询当前模式：

- `token` 模式用于桌面版和仅监听本机且未设密码的情况。每次启动生成随机令牌，浏览器访问 `/open?token=…` 时会换成 Cookie 并以 303 跳转到首页，令牌不会留在地址栏里。无效令牌或非 `token` 模式返回 403 纯文本。
- `password` 模式用于 NAS 和局域网。主人和家人共用登录框，输入的密码决定身份。所有自建角色都是 `family`。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /health` | 免登录。返回 `{"status": "ok"}` |
| `GET /session` | 免登录。返回 `{"authenticated": bool, "mode": "token" \| "password", "role": "owner" \| "family" \| null, "can": […]}`。主人有全部五项，未登录为空列表，家人另有 `role_name` |
| `POST /session` | 免登录。传 `{"password": "…"}`，成功后写入 HttpOnly Cookie，有效期 30 天并在使用中顺延，返回 `200 {"authenticated": true, "role": "owner" \| "family"}` |
| `POST /session` 带 `"device"` | 仅主人（家人传 `"device"` 返回 403）。给 App 使用，`"device"` 为 1 到 100 字的名称。不设 Cookie，返回 `201 {"authenticated": true, "role": "owner", "token": "…"}`，长期有效直到撤销 |
| `DELETE /session` | 退出当前会话（主人和家人均可），清除 Cookie 并附带 `Clear-Site-Data: "cache"`，返回 204 |
| `PUT /password` | 仅主人。传 `{"current", "new"}`，新密码长度为 8 到 1024 个字符，且不能与家人密码相同（否则 400 `same_password`）。使所有已登录会话和长期令牌失效，为当前浏览器签发新 Cookie，返回 `200 {"authenticated": true}` |
| `GET /roles` | 仅主人且仅密码模式。返回 `{"roles":[{"id","name","created_at","can"}]}`，所有角色接口均不返回密码或散列 |
| `POST /roles` | 传 `{"name":"爱人","password":"…","can":["upload","download"]}`。省略 `can` 时默认上传和下载，空数组表示只能看。返回 201 和角色对象 |
| `PATCH /roles/{id}` | 可传 `name`、`password`、`can` 中的任意项。权限整组替换，密码省略或留空不变。返回更新的角色对象 |
| `DELETE /roles/{id}` | 删除角色，返回 204。删除或改密码只撤销该角色的全部会话，改名和权限从下一次请求起生效 |
| `GET /tokens` | 仅主人。返回所有长期令牌列表 `{"tokens": [{"id", "name", "created_at", "seen_at"}]}` |
| `POST /tokens` | 仅主人。传 `{"name"}`，名称 1 到 100 字。返回 `201 {"name", "token"}`，令牌原文只在创建时返回一次 |
| `DELETE /tokens/{id}` | 仅主人。撤销指定令牌，成功返回 204，不存在返回 404 |

原生客户端和脚本使用 `Authorization: Bearer 令牌` 请求头。浏览器使用 `pinejay_session` Cookie。`POST`、`PUT`、`PATCH` 和 `DELETE` 请求必须来自同一站点，服务端会检查 `Host`、`Origin` 和 `Sec-Fetch-Site`，且带请求体的请求必须设置 `Content-Type: application/json`，请求体上限为 4 MB。

同一来源连续输错 5 次密码后触发锁定（所有密码共用计数，家人成功登录不会清零；距上次输错或锁定结束满 1 小时后计数归零），IPv6 按 `/64` 网段合并统计。锁定时长从 30 秒起逐次翻倍，最长 15 分钟，即 900 秒。锁定期间返回 429 `too_many_attempts`，响应头的 `Retry-After` 和响应体 `details.retry_after` 为剩余秒数。

### 家人角色与权限

角色管理仅主人可用，令牌模式无此接口。最多 10 个角色，名字去掉首尾空白后为 1 到 40 字且不能重名。密码 8 到 1024 个字符，和主人或其他角色重复时返回 400 `same_password`。未知权限返回 400。升级到 user.db 第 9 版时，旧家人密码迁到“家人”角色，默认可上传和下载，家人须重新登录。

家人始终可以查看图库、照片、视频、地图、人物、相册、旅行、文件夹内容并搜索。以下操作按 `GET /session` 的 `can` 放行。每个请求独立验权，未开放返回 403 `forbidden`。

| 权限 | 接口和范围 |
|---|---|
| `upload` | `PUT /uploads`、`POST /files/lookup`、`POST /scan`（仅空对象，返回 202 和 `{}`，不能确认移除或查询状态） |
| `download` | `GET /photos/download`、`GET /files/{id}/original`、`GET /files/{id}/edited` |
| `star` | `POST /photos/star`、`PATCH /photos/{id}` 的 `starred` |
| `albums` | `POST /albums`、`PATCH /albums/{id}`、`PUT /albums/order`、`POST /albums/{id}/photos` 及其 `/remove`、`/move`。家人新建时必须有可见照片，排序只传可见编号 |
| `info` | `PATCH /photos/{id}` 的 `description`、`taken_at`、`place`，`POST /photos/correct`，`GET /places` 和 `PATCH /people/{id}` 的 `name` |

星标和相册全家共用。混合修改逐字段检查，任何一项未授权都不写入。隐藏编号按不存在处理，混合相册排序保留不可见项的位置。其余管理、写入、扫描状态、人物合并、批量改时间、分享管理、RawLab 和 `/mcp` 等接口仅主人可用。分享链接只按独立的分享范围授权。

照片文件夹勾选 `family_hidden: true` 后，其中的照片对家人完全不可见（列表、总数、时间线、地图、人物与头像、相册计数与封面、旅行、找相似、连拍、一句话搜索、筛选项、直接按编号访问图片/视频/原文件/修好的图均不出现；只在隐藏文件夹中出现的人物、相册、旅行也一并隐藏）。家人在 `GET /folders` 和 `GET /photos/{id}` 中看不到服务器完整路径，只看到文件夹名称和相对路径；看修过的可见照片时默认显示修好的图、可切原片。有下载权限时可调用 `GET /files/{id}/edited` 下载，但 `edits` 只保留 `summary.look` 与 `updated_at`，不暴露编辑参数、快照与文件指纹。

## 语言

接口根据请求头 `Accept-Language` 中排第一位的语言决定返回中文还是英文地名与旅行标题。请求头为空、为 `*` 或以 `zh` 开头时返回中文，其他情况返回英文。用户自己填写且没有英文对照的地名保持原样。关键词搜索 `q` 和地点筛选 `place` 同时匹配中英文地名。

## 错误格式

错误响应统一使用下面的 JSON 结构，并带上 `Cache-Control: no-store`：

```json
{"error": {"code": "invalid_parameter", "message": "iso_min：值不对", "details": {"parameter": "iso_min"}}}
```

`code` 用于界面按语言翻译，`message` 是中文兜底提示。

| HTTP 状态码 | code |
| --- | --- |
| 400 | `invalid_request`、`invalid_parameter`、`invalid_cursor`、`invalid_setting`、`weak_password`、`same_password`、`folder_not_found`、`folder_contains_data`、`empty_file` |
| 401 | `not_authenticated`、`wrong_password` |
| 403 | `forbidden`、`cross_site_request`、`path_not_allowed` |
| 404 | `not_found`、`photo_not_ready`、`file_missing`、`not_playable` |
| 405 | `method_not_allowed` |
| 413 | `request_too_large` |
| 415 | `unsupported_media_type`、`unsupported_file` |
| 409 | `conflict`、`folder_overlaps`、`semantic_unavailable`、`photo_not_ready`、`upload_consent_required`、`name_taken`、`file_changed`、`inbox_not_set`、`folder_not_writable` |
| 421 | `host_not_allowed` |
| 429 | `too_many_attempts` |
| 500 | `internal_error`、`render_failed` |
| 502 | `model_unreachable`、`adjust_unreachable`、`update_check_failed` |
| 503 | `folder_offline` |
| 507 | `disk_full` |

其中 404 的 `photo_not_ready` 表示缩略图、预览图或人物头像文件尚未准备好，409 的 `photo_not_ready` 表示用 `similar_to` 找相似时目标照片尚未生成图像向量。413 的请求体上限为 4 MB，上传照片和修图成片另有各自的上限。421 表示使用了未在 `PINEJAY_ALLOWED_HOSTS` 中登记的外部域名访问。507 的 `disk_full` 表示写入数据目录或收件箱时硬盘已满（包括写入 SQLite 返回空间不足或系统返回 `ENOSPC`），本次改动未保存，清出空间后可重试。

## 自带的与推测的信息

可能存在误差的字段会写明来源。`inferred: true` 表示该值来自算法推测或规则校正，界面应当标明并允许修改。

拍摄时间 `taken.source` 取值如下：

| 值 | 含义 | inferred |
| --- | --- | --- |
| `camera` | 照片元数据自带的拍摄时间 | 否 |
| `manual` | 用户手动修改的时间 | 否 |
| `clock` | 相机时钟偏差，按规则校正 | 是 |
| `zone` | 相机设为家里时区，已按手机照片换成当地时间 | 是 |
| `folder` | 从文件夹名称里的日期推断，时分秒无意义 | 是 |
| `file` | 文件修改时间，刚扫描到且尚未读出元数据时也临时使用它 | 是 |

地点 `place.source` 取值包括 `gps`、`manual`、`nearby` 和 `model`。`gps` 来自照片本身，`manual` 由用户填写，`nearby` 借用世界时前后两小时内另一张带定位照片的坐标，`model` 由视觉模型结合当天画面判断，可能只精确到省或国家。`nearby` 和 `model` 的 `inferred` 都为 `true`。`name_inferred: true` 表示坐标可靠，但地名来自模型判断。

描述 `description.source` 取值为 `model` 或 `manual`，前者的 `inferred` 为 `true`。

`taken.at`、`camera_at` 和 `automatic_at` 一律是拍摄地当地时间，不带时区偏移，格式为 `2024-05-01T18:30:00`。其余时间字段，如 `added_at`、`created_at`、`updated_at`、`scanned_at`、`seen_at` 和 `started_at`，都带时区偏移。

## 照片库概况

`GET /library` 返回全库统计和功能状态：

```json
{
  "version": "0.1.0",
  "platform": "darwin",
  "library_id": "3f9a…",
  "rawlab_connected": true,
  "photos": 1234,
  "videos": 120,
  "first_taken_at": "2020-01-01T10:00:00",
  "last_taken_at": "2026-11-28T16:20:00",
  "copies": 12,
  "starred": 45,
  "albums": 6,
  "todo_album_id": 2,
  "inbox_folder_id": 3,
  "features": {
    "semantic_search": "ready",
    "vision": "off",
    "people": "off",
    "auto_adjust": "not_installed",
    "place_names": true,
    "metadata_reader": "exiftool"
  }
}
```

字段说明如下：

- `rawlab_connected` 表示有 RawLab 设备令牌或有过编辑记录，家人始终为 `false`。
- `library_id` 是保存在 `user.db` 里的长期图库编号，重建 `library.db` 或从备份恢复后都保持不变，供 RawLab 识别图库。
- `todo_album_id` 是待修清单对应的普通相册编号，未指定或相册被删除后为 `null`。
- `inbox_folder_id` 是收件箱（从手机传来的照片存进哪个照片文件夹）的编号，没设时为 `null`，家人没有上传权限或收件箱隐藏时也是 `null`。
- `photos` 不计入被折叠的重复照片、连拍副张和实况照片的附属视频，`videos` 是其中的视频数量，`copies` 是内容完全相同的多余副本数。
- `features.semantic_search` 可取 `ready`、`preparing`、`off` 或 `not_installed`。
- `features.vision` 可取 `ready` 或 `off`。
- `features.people` 与 `features.auto_adjust` 可取 `ready`、`off` 或 `not_installed`。
- `features.place_names` 固定为 `true`。
- `features.metadata_reader` 可取 `exiftool` 或 `basic`。

## 照片

### `GET /photos`

返回一页照片列表：

```json
{
  "photos": [{
    "id": 42,
    "taken": {"at": "2024-05-01T18:30:00", "source": "camera", "inferred": false},
    "width": 1600,
    "height": 1067,
    "adjusted": false,
    "edited": false,
    "starred": false,
    "tucked": false,
    "available": true,
    "has_raw": true,
    "burst": 0,
    "description": "窗台上的猫",
    "small_url": "/api/v1/photos/42/small?view=original&v=…",
    "thumb_url": "/api/v1/photos/42/thumb?view=original&v=…",
    "preview_url": "/api/v1/photos/42/preview?view=original&v=…",
    "large_url": "/api/v1/photos/42/large?view=original&v=…",
    "color": "#5d6e7b",
    "video": null,
    "place_name": "丽江",
    "place_inferred": false
  }],
  "next_cursor": "…",
  "total": 1234,
  "has_videos": true
}
```

返回字段说明如下：

- `width` 和 `height` 已按照片方向转正，用于在加载图片前计算排版比例。生成预览后给出预览图宽高，之前给出原片宽高，未知时为 `null`。请不要把它们当作原片分辨率，原片分辨率在详情接口的 `camera` 对象里。
- `small_url`、`thumb_url` 和 `preview_url` 包含内容指纹 `v` 和视图标记 `view`，应当原样请求而不要自行拼接。预览尚未生成时三者为 `null`；离线硬盘仅保留小图档位时 `small_url`/`thumb_url` 仍有效而 `preview_url` 为 `null`。`large_url` 是给 4K 屏幕看大图用的一档，还没做好、原图不够大或是视频时为 `null`，这时用 `preview_url`。`color` 是照片的平均色（`#rrggbb`），图片未加载完前可用作格子底色，未算好时为 `null`。
- `video` 对照片为 `null`；对视频为 `{"status", "duration", "width", "height", "fps", "codec", "hdr", "playable", "parts", "original"}`，其中 `status` 为 `"ready"` / `"pending"`（尚未读出信息） / `"failed"`（读信息失败）；`parts` 按播放顺序给出可直接自动播放的 `[{"url", "duration"}]`，不可自动播放时 `playable` 为 `false` 且 `parts` 为空数组；已读出信息且原片全部为 `.mp4`/`.mov` 时 `original` 为 `{"size", "parts": [{"url", "duration"}]}`（`url` 带 `source=original`），否则为 `null`。
- `burst` 在一叠连拍的封面照片上等于整叠张数，其余照片为 `0`。
- `place_name` 是最具体的一级地名，可能是市、省或国家，未知时为 `null`。`place_inferred` 为 `true` 表示地点或地名是推测的。
- `available: false` 表示照片所在文件夹目前未连接，缩略图和预览图仍可访问。
- `total` 和 `has_videos` 只在未传 `cursor` 的第一页返回。
- `next_cursor` 原样传给下一页的 `cursor` 参数，其余查询条件保持不变。为 `null` 表示已经到达末尾。

分页与排序参数如下：

| 参数 | 说明 |
| --- | --- |
| `limit` | 每页张数，范围 1 到 500，默认 100 |
| `cursor` | 上一页返回的 `next_cursor` |
| `include` | 可选，设为 `file` 时每张照片额外返回主要文件 `file: {"id", "name", "kind", "size", "fingerprint", "download_url"}`（多文件优先选有编辑记录的，其次 RAW，再次主文件）。不传时不附加该字段，也不增加查询开销 |
| `sort` | 排序方式，可取默认 `newest`，以及 `oldest`、`added`、`best`、`name` 或 `album`。`name` 按子目录与文件名升序排列（同一层内即按文件名排序，不区分大小写）；选 `album` 时必须同时传 `album_id` |
| `semantic` | 一句话描述画面，按相似程度排序并忽略 `sort`。结果分三段：用户自己写过的内容（手动描述、文件夹名、文件名）包含全部搜索词的照片排在最前面；其次是画面足够像的照片；最后是模型描述、标签等文字包含全部搜索词但画面未过线的照片。有向量的结果附加 `score`。其余不够像的照片不直接列出，第一页附加 `less_similar` 表示其余张数，`less_similar_cursor` 是其余照片的开头位置，配合 `loose` 使用。不能与 `similar_to` 同时使用 |
| `loose` | 设为 `true` 时与 `semantic` 或 `similar_to` 配合使用，把不太像的照片也一起列出。同时传入 `less_similar_cursor` 的值作为 `cursor`，就只取其余的照片 |
| `similar_to` | 照片编号，返回画面相似的照片（不含目标照片本身）并忽略 `sort`，结果附加 `score`。默认先列最像的前 100 张，其余不直接列出；第一页附加 `less_similar` 表示其余张数，`less_similar_cursor` 是其余照片的开头位置，配合 `loose` 使用。不足或等于 100 张时全部列出且 `less_similar` 为 `0`、`less_similar_cursor` 为 `null`。不能与 `semantic` 同时使用 |

以下筛选参数对所有条件取交集，`GET /photos/timeline`、`GET /photos/highlights` 和 `GET /photos/map` 也支持这组参数。传入不认识的参数名会返回 400 `invalid_parameter`。布尔参数接受 `true`、`false`、`1` 和 `0`。

| 参数 | 说明 |
| --- | --- |
| `q` | 关键词，空格分隔，每个词都要命中描述、标签、相机、镜头、地点、人名、目录或文件主干名 |
| `exclude` | 排除词，空格分隔，命中任一词的照片不返回 |
| `month` | 月份，格式为 `YYYY-MM` |
| `year` | 年份，格式为四位整数，如 `2024` |
| `date_from` | 起始日期，格式 `YYYY-MM-DD`，含当天 |
| `date_to` | 截止日期，格式 `YYYY-MM-DD`，含当天 |
| `added_since` | 入库日期下限，格式 `YYYY-MM-DD` |
| `starred` | 布尔值，是否只看星标或未加星标的照片 |
| `edited` | 布尔值，是否只看用 RawLab 手动修过或未修过的照片 |
| `tucked` | 归档筛选（截图、证件和用户自己归档的照片），可取 `hide`（默认，不显示）、`only`（只看归档）或 `all`（一起显示）。按文件夹、普通相册、文字或一句话搜索时默认一起显示；自动相册未写 `tucked` 时按 `hide`，写了 `only`/`all` 时按指定值 |
| `has_raw` | 布尔值，是否包含 RAW 文件 |
| `media` | 媒体类型，可取 `photo` 或 `video`，只看照片或只看视频 |
| `has_place` | 布尔值，是否有地点记录 |
| `available` | 布尔值，所在文件夹是否在线 |
| `hide_defects` | 布尔值，为 `true` 时排除带有缺陷标签的照片 |
| `album_id` | 相册编号 |
| `folder_id` | 照片文件夹编号，指定后会包含多余副本。未传 `dir` 时默认包含全部子目录；传 `include_subfolders=false` 则只看该文件夹根目录的直接照片 |
| `dir` | 照片文件夹内的相对子目录（支持 `/` 或 Windows `\`，空字符串表示根目录），指定后会包含多余副本。默认只看这一层的直接照片，配合 `include_subfolders=true` 可包含更深层的子目录 |
| `include_subfolders` | 布尔值，需与 `folder_id` 或 `dir` 一起使用。控制是否包含更深层的子目录 |
| `person_id` | 人物编号；可重复传递（或自动相册 `filters` 里传整数数组），筛选这些人同时出现的照片 |
| `include_copies` | 布尔值，为 `true` 时连内容相同的副本、连拍副张和压缩小图也一起列出 |
| `camera` | 相机完整名称，取值见 `facets.cameras` |
| `lens` | 镜头完整名称，取值见 `facets.lenses` |
| `iso_min` | 最小 ISO 整数 |
| `iso_max` | 最大 ISO 整数 |
| `aperture_max` | 最大光圈 F 值上限，如 `2.8` |
| `focal_min` | 最小等效焦距，单位毫米 |
| `focal_max` | 最大等效焦距，单位毫米 |
| `shutter_min` | 最快快门下限，单位秒 |
| `shutter_max` | 最慢快门上限，单位秒 |
| `formats` | 扩展名，可重复传递多个，命中任一即可 |
| `place` | 国家、省或市名称，空格分隔，每个词都要命中 |
| `place_source` | 地点来源，可重复传递 `gps`、`nearby`、`model`、`manual`，命中任一即可 |
| `bbox` | 地理范围，格式为 `南,西,北,东`。西大于东表示跨越 180 度经线 |
| `scene` | 场景标签，可重复传递，每个都要具备，取值见 `facets.tags` |
| `lighting` | 光线标签，可重复传递，每个都要具备 |
| `traits` | 画面特征标签，可重复传递，每个都要具备 |
| `color_mood` | 色彩情绪标签，可重复传递，每个都要具备 |
| `people` | 人数标签，可重复传递，命中任一即可 |
| `time_of_day` | 时段标签，可重复传递，命中任一即可 |
| `weather` | 天气标签，可重复传递，命中任一即可 |
| `min_aesthetic` | 最低美观评分，整数 1 到 5 |

### `GET /photos/timeline`

返回按月统计的照片数量，最新的月份在前：

```json
{"total": 1234, "has_videos": true, "months": [{"month": "2024-05", "count": 320}]}
```

大照片库建议先请求时间轴接口，按每月张数预留高度，滚到对应月份时再用 `month` 参数分页拉取该月照片。

### `GET /photos/highlights`

按年、按月看时用的代表照片。必填参数 `by` 取 `year`（每个月 1 张）或 `month`（每个月最多 12 张），其余参数与 `GET /photos/timeline` 相同，各月张数也与它一致：

```json
{"total": 1234, "has_videos": true, "months": [{"month": "2024-05", "count": 320, "photos": [
  {"id": 88, "taken_at": "2024-05-02T10:00:00", "small_url": "/api/v1/photos/88/small?…", "color": "#336699", "video": null}
]}]}
```

- 最新的月份在前，月份里的照片按拍摄时间从早到晚。没有照片的月份不返回。视频的 `video` 为 `{"duration": 12.5}`，时长未知时为 `null`。
- 挑选标准与往年今天相同：优先星标、修过和模型美观分高的；不用截图证件、敏感文字、失焦/抖动/误拍、归档的和所在文件夹未连接的。先每天一张，不够 12 张再从各天补，同一天的两张至少隔一小时，多次查询结果固定。整个月都不合适时返回该月最早的一张。
- 家人登录时按可见文件夹过滤，隐藏文件夹中的照片不会出现，也不计入张数。

### `GET /photos/memories`

按客户端传入的设备本地日期（必填查询参数 `date=YYYY-MM-DD`）返回往年同一天的代表照片，每年 1～2 张，最新的年份在前：

```json
{"date": "2026-06-15", "mode": "exact", "items": [{"year": 2023, "years_ago": 3, "photo": {…}}]}
```

- 仅选用拍摄时间可靠（`taken_src` 为 `camera`、`clock`、`zone` 或 `manual`）且所在文件夹在线的照片，排除截图证件、敏感文字、失焦/抖动/误拍，同一叠连拍只取一张；优先挑选星标、修过和模型美观分高的照片，同一天多次查询结果固定。
- 平年 `02-28` 并入往年闰年的 `02-29`。当天没有命中时自动查找前后 3 天（`mode` 为 `"nearby"`），仍无命中时返回 `mode: "empty"` 与空 `items`。
- 家人登录时按可见文件夹过滤，隐藏文件夹中的照片不会出现。

### `GET /photos/facets`

返回全库的筛选维度和对应张数，包含 `cameras`、`lenses`、`years`、`formats`、`places`、`tags` 以及已归档的张数 `tucked`。

### `GET /photos/understand`

只读，不查照片列表。把搜索框里的输入按空格拆开，识别出其中能直接变成 `GET /photos` 筛选条件的部分，其余词留在 `rest` 里供按画面或按文字查找。

| 参数 | 说明 |
| --- | --- |
| `q` | 搜索框里的原文 |
| `plain` | 可重复，用户要求改回普通词处理的片段，不再按条件识别 |

返回格式如下：

```json
{
  "parts": [
    {"text": "朵朵", "kind": "person", "label": "朵朵", "filters": {"person_id": 3}},
    {"text": "2019", "kind": "year", "label": "2019", "filters": {"year": 2019}}
  ],
  "rest": "海边"
}
```

- `kind` 取值为 `person`、`place`、`year`、`camera` 或 `file`。`person`、`place`、`year` 每种最多识别一个，同类的其余词留在 `rest` 里；人名与地名重名时人名优先。
- `filters` 可直接与现有筛选参数合并后传给 `GET /photos`、`GET /photos/timeline` 或 `GET /photos/map`。其中 `camera` 和 `file` 使用 `q` 参数。
- 地名按 `Accept-Language` 返回中文或英文 `label`，匹配时中英文及带不带“省、市”都识别。中文两个字以上的人名和地名出现在词的开头或结尾、去掉后只剩虚字或仍剩至少两个字时也会拆出。

### `GET /photos/map`

接受全部照片筛选参数，另加 `zoom` 和 `view` 参数。`zoom` 为 0 到 19 的整数，默认 2。`view` 为当前可视区域，格式同 `bbox`。返回按屏幕 56 像素格子聚类的点位列表：

```json
{
  "total": 1234,
  "in_view": 800,
  "without_place": 120,
  "relief": 6,
  "points": [{
    "count": 19,
    "lat": 26.87,
    "lon": 100.23,
    "inferred": false,
    "photo_id": 42,
    "thumb_url": "/api/v1/photos/42/small?view=original&v=…",
    "bbox": "26.80000,100.10000,26.90000,100.30000"
  }]
}
```

其中 `bbox` 可直接传给 `GET /photos` 查看该点位下的照片。`inferred: true` 表示只有大致位置（视觉模型推测，或用户只填了地名未填坐标时按城市或地区中心点标出）。`relief` 是地形图块画到了第几级，没有图块或者设置里关掉了地形时是 0。图块的地址是 `/relief/{light 或 dark}/{z}/{x}/{y}.webp`，里面没有照片数据，不用登录，海上没有图块的地方返回 404。

### `GET /photos/{id}`

返回列表项的全部字段，并增加以下字段：

- `taken` 增加 `camera_at` 和 `automatic_at`，分别是相机记录的原始时间和撤销手动修改后将恢复到的时间。
- `added_at` 为入库时间，带时区。
- `adjustment` 为 `{"keep_original": bool, "changes": [{"field", "value"}], "download_url", "download_edge"}`。`download_edge` 为 `null` 表示下载到的是全尺寸图，否则是长边的像素数。没有修图、无需调整或开关关闭时整项为 `null`。
- `place` 为包含 `source`、`inferred`、`name_inferred`、`lat`、`lon`、`country`、`province`、`city`、`from_photo_id` 和 `minutes_apart` 的对象，无地点时为 `null`。后两项只在 `source` 为 `nearby` 时有值。
- `description` 为 `{"text", "source", "inferred", "model_text"}` 或 `null`。`model_text` 是视觉模型给出的原始描述（未看过时为 `null`）；用户手写描述后 `text` 为手写内容，模型原话仍可通过 `q` 搜到。
- `camera` 包含 `name`、`lens`、`focal_mm`、`focal35_mm`、`fnumber`、`exposure_s`、`iso`、`ev_comp`、`flash`、`white_balance`、`picture_style`、`sensor`、`width`、`height` 和 `altitude_m`。
- `tags` 在视觉模型看过后返回 `{"inferred": true, "model", "people", "time_of_day", "weather", "aesthetic", "keywords", "subjects", "scene", "lighting", "color_mood", "colors", "traits", "defects"}`，未看过时为 `null`。
- `folder` 为 `{"id", "path", "dir"}`。
- `files` 为关联文件列表 `[{"id", "rel_path", "name", "kind", "role", "size", "fingerprint", "download_url"}]`。
- `file` 为按与 `GET /photos?include=file` 同一规则选出的主要文件 `{"id", "name", "kind", "size", "fingerprint", "download_url"}`（无文件时为 `null`）。
- `edits` 为这张照片上未清除的 RawLab 手动编辑摘要列表 `[{"file_id", "file_name", "version", "seq", "fingerprint", "summary", "updated_at"}]`，按最近修改排序；没有时为空数组。
- `render` 为这张照片当前已传到 RawLab Photos 的 RawLab 修图成片摘要 `{"version", "current", "full", "width", "height", "size", "download_url"}`，没有时为 `null`。同一张照片有多个文件（如 RAW + JPEG）时，先按与 `file` 相同的优先级定出主编辑文件，只用那个文件的成片，不借用另一文件的成片。其中 `current` 表示成片对应的编辑版本是否与当前编辑版本一致；`full` 为 `true` 时是全尺寸图、`download_url` 指向 `/api/v1/files/{id}/edited`，`false` 时为 `null`。
- `copies` 为内容完全相同的其他照片位置列表，格式同 `/copies`。
- `similar` 为 `{"burst": [...], "burst_start": 0, "burst_total": 0, "burst_cover": null, "small": [...]}`，其中 `burst` 是这一叠连拍里前后各 100 张以内的照片，按时间排序。`burst_start` 是其中第一张在整叠里的序号，从 0 开始，`burst_total` 是整叠张数，`burst_cover` 是封面照片的编号。`small` 是归在这张下面的压缩小图位置。
- `album_ids` 为所属相册编号数组。
- `people` 为画面中认出的人物列表 `[{"id", "name"}]`，从左到右排列。未开启人物功能时为空数组。
- `problems` 为该照片各步骤的失败记录 `[{"stage", "attempts", "message"}]`。
- 仅主人：视频已读出信息但放不了时，`video` 里多一个 `small`：`{"state": "none"}`（还没选它所在的文件夹，可以生成）、`"queued"`、`"working"`、`"paused"`（已暂停生成）或 `{"state": "failed", "message"}`；生成好以后 `playable` 变为 `true`，不再有 `small`。家人和分享链接没有这个字段。

### `PATCH /photos/{id}`

只提交需要修改的字段，返回更新后的完整详情。所有改动只保存在 RawLab Photos 数据库里，不写入照片文件。

| 字段 | 说明 |
| --- | --- |
| `starred` | 布尔值，设置或取消星标 |
| `taken_at` | 当地时间 `YYYY-MM-DDTHH:MM[:SS]` 或 `YYYY-MM-DD`，传 `null` 撤销手动修改 |
| `place` | `{"lat", "lon"}` 或 `{"country", "province", "city"}`，两者也可同时提供。只提供地名且能匹配到内置或自定义地名数据时，会自动填入城市或地区的大致中心点并在地图上按推测位置标出。传 `null` 撤销手动修改 |
| `description` | 5000 字以内的文字，传 `null` 或空字符串撤销手动修改 |
| `keep_original` | 布尔值，`true` 表示这张照片显示原片，`false` 表示使用自动修图结果 |
| `tucked` | 布尔值，`true` 表示归档，不显示在照片墙，`false` 表示取消归档；手动选择优先于自动判断且重扫、重看图不会改回 |

### 其他照片接口

| 方法与路径 | 说明 |
| --- | --- |
| `GET /places` | 查询参数 `q` 为地名关键词，中英文均可；为空时返回库里最常用的地点。返回 `{"places": [{"country", "province", "city", "name"}]}`，最多 8 条。结合照片库已有地点与附带地名数据；`country`、`province`、`city` 可直接传给 `PATCH /photos/{id}` 的 `place`，`name` 按 `Accept-Language` 返回展示用的地名 |
| `POST /photos/star` | 传 `{"photo_ids": […], "starred": bool}`，最多 10000 张，全部成功或全部回滚 |
| `POST /photos/correct` | 需要 `info` 权限，家人只能改自己看得到的照片。一次对最多 10000 个照片编号批量改地点或时间（自动展开整叠连拍与重复副本；家人不可见的文件夹不改也不返回），整批在一个事务里全部成功或全部回滚。支持五种互斥写法：`{"photo_ids": […], "place": {…}, "skip_gps"?: bool}`（`skip_gps: true` 时仅跳过地点来源为 `gps` 的照片）、`{"photo_ids": […], "shift_s": int}`（整体挪动秒数，超年份范围返回 400）、`{"photo_ids": […], "date": "YYYY-MM-DD"}`（改成同一天并保留各自时分秒）、`{"photo_ids": […], "reset": true}`（清除手动地点与时间，换回自动结果）和撤销 `{"before": [{"photo_id", "taken_at"?, "place"?}, …]}`（原样传回上次返回的 `before`，逐项检查格式与权限）。返回 `{"changed", "skipped", "before"}`，其中 `changed` 和 `skipped` 按传入的格子数计数；列表、详情和文字搜索立即可见新地点与时间，旅行和连拍交由后台补算 |
| `POST /photos/tuck` | 仅主人。传 `{"photo_ids": […], "tucked": bool}`，批量归档或取消归档（作用于整叠连拍与重复副本），最多 10000 张 |
| `GET /photos/{id}/small` | 返回长边 320 像素的 WebP（旧图转换完成前可能临时返回旧版 JPEG）。可传 `view=original`、`view=adjusted` 或 `view=edited`，不传时按“手动修图成片 → 自动修图 → 原图”的顺序返回。传入正确的 `v` 参数时允许长期缓存（`immutable`），支持 `ETag` 和 304 |
| `GET /photos/{id}/thumb` | 返回长边 480 像素的 WebP，参数和缓存行为同上 |
| `GET /photos/{id}/preview` | 返回长边 1600 像素的 AVIF；当请求头 `Accept` 不含 `image/avif` 时临时转为 JPEG，响应始终带 `Vary: Accept`，参数和缓存行为同上 |
| `GET /photos/{id}/video` | 播放视频流（可选查询参数 `part`，从 0 开始，默认 0，对应分段视频的各段；可选 `source=original` 按原片分段读取 `.mp4`/`.mov` 原文件）。不传 `source` 时优先返回小副本（`Content-Type: video/mp4`），其次返回浏览器可直接播放的原片，再其次返回后台生成好的 720p 小视频（见[小视频](#小视频)），都没有返回 404 `not_playable`；`source=original` 在原片不是 `.mp4`/`.mov` 时返回 404 `not_playable`，非法 `source` 返回 400。复用原文件校验与分段读取（`Range`、`ETag`、304、离线 503、越权 403） |
| `GET /photos/{id}/large` | 给 4K 屏幕全屏用的 AVIF：横片放进 3840×2160，竖片长边 2560，不放大。没有这一档时返回 1600 那档，并且不设长期缓存。格式转换、参数和其余缓存行为同 `preview` |
| `GET /photos/{id}/adjusted` | 下载自动修图的结果，`Content-Type: image/jpeg`，文件名固定为 `原名-自动修图.jpg`，带相机、镜头、时间和曝光信息，不带定位和机身序列号。装了 RawLab 命令行程序时按存着的参数现做全尺寸图，要等几秒到几十秒，同时只做一张，做完不保存；没装时返回存着的那张预览（长边 1600 像素）。要用到 RAW 原文件，文件夹断开、文件不在或被改动时的错误与下载原文件相同；没有自动修图的结果返回 404 `not_ready`，RawLab 没做成返回 500 `render_failed` |
| `GET /photos/download` | 把几张照片的原文件打成一个 zip 边读边下（支持 `HEAD`）。`ids` 是逗号隔开的照片编号，最多 500 张；RAW 和 JPEG 都在内，相机自带的小视频和缩略图不在内；重名的加序号。有文件拿不到时其余照给，包里的 `没有下载到的文件.txt` 写明是哪些和原因；一个都拿不到时返回第一个的错误 |
| `GET /files/{id}/original` | 流式下载已登记的原文件（支持 `GET` 和 `HEAD`），以 `Content-Disposition: attachment` 返回正确的中英文文件名。支持 `Range`、`If-Range`、`ETag` 与 `If-None-Match`（304）。文件夹断开返回 503 `folder_offline`，文件不存在返回 404 `file_missing`，文件在磁盘上被改动返回 409 `file_changed`，符号链接或越界路径返回 403 `path_not_allowed` |
| `GET /files/{id}/edited` | 流式下载该文件对应的 RawLab 全尺寸修图成片（支持 `GET`、`HEAD`、`Range`、`ETag` 与 304），`Content-Type: image/jpeg`，下载文件名固定为 `原名-已修.jpg`。尚未传全尺寸图或编辑已清除时返回 404 `not_ready` |

照片编号在重建 `library.db` 或文件搬动后可能会发生变化，客户端不要长期保存数字编号。

## RawLab 编辑与文件指纹

编辑记录以 32 位小写十六进制文件内容指纹为主键保存在 `user.db`，与星标标记、照片编号和文件编号都无关。同一张照片里的 RAW、JPEG、增强 DNG 指纹不同，编辑各自独立；相同内容放在两个位置时共用同一条编辑，两处都会显示为已修；连拍组里修过的照片会直接显示并在整理时作为连拍封面优先保留。RawLab Photos 原样保存 `state` 和 `unknown_slices` 两个 JSON 对象，不解读也不裁剪未知字段；单条编辑的 `state` 加 `unknown_slices` 最多 2 MB，超过返回 413 `request_too_large`。`summary` 为可选只读摘要 `{"look", "monochrome", "hdr", "local_adjustments", "crop_aspect"}`，会写入照片详情和搜索词。

筛选、详情、搜索都只认指纹相同；记录的文件位置只作为提示：当某个文件自己没有编辑记录、内容不是从别处搬来的、且有一条未清除的编辑记着这个位置（忽略大小写）时，`GET /files/{id}/edit` 会通过 `previous` 给出旧编辑内容，由 RawLab 询问用户要不要沿用。用户沿用时直接往返回的当前 `fingerprint` 写 `PUT /edits/{fingerprint}`（`expected_version: 0`）；选不沿用时往当前 `fingerprint` 调 `DELETE /edits/{fingerprint}?expected_version=0`，以后不再提示（旧指纹记录原样保留，万一旧文件拷回仍按指纹自动接上）。

服务端维护一个随机的 `epoch`（存在 `user.db` 中），首次建库、`user.db` 丢失重建以及每次从备份恢复后都会换新的。客户端收到回复或增量列表后应对比 `epoch`：如果 `epoch` 变了，说明服务端的 `seq` 与 `version` 可能已回退，客户端必须把同步游标重置为 `after=0` 重新拉取一遍，本机尚未上传的修改按冲突处理。文件编号和照片编号在搬动、删除或重建 `library.db` 后随时会变，客户端应按指纹保存编辑，需要编号时调用 `POST /files/lookup` 查询。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /files/{id}/edit` | 读取这个文件当前指纹对应的编辑，返回 `{"epoch", "file_id", "photo_id", "file_name", "fingerprint", "version", "seq", "cleared", "state", "unknown_slices", "summary", "updated_at", "snapshots", "previous", "auto_recipe"}`。从未修过时 `version` 为 `0`、`cleared` 为 `false`、`state` 为 `null`；`previous` 平时为 `null`，同位置有未清除的旧编辑可沿用时返回 `{"fingerprint", "version", "state", "unknown_slices", "summary", "updated_at"}`；`auto_recipe` 在该文件有自动修图（`auto_adjust` 开启且已调整）且未设“保留原样”时返回原始自动修图参数，否则为 `null` |
| `PUT /edits/{fingerprint}` | 按 32 位小写十六进制指纹写入编辑，不要求文件已在库里（`files` 可为空，文件出现后自然对上）；传 `{"expected_version", "expected_epoch"?, "state", "unknown_slices"?, "summary"?, "save_snapshot"?}`。返回 `{"epoch", "fingerprint", "files": [{"file_id", "photo_id"}], "version", "seq", "cleared", "state", "unknown_slices", "summary", "updated_at", "snapshots"}`。指纹格式不对返回 400；`expected_epoch` 或 `expected_version` 不符返回 409 `conflict`，并在 `details` 中给出 `reason`（`epoch_changed` 或 `version_mismatch`）、`epoch` 和 `current`；`save_snapshot: true` 时会把被替换的旧版本存成快照（每个指纹最多留 3 份） |
| `DELETE /edits/{fingerprint}` | 按 32 位小写十六进制指纹清除编辑，同样不要求文件已在库里；通过查询参数或请求体传 `expected_version`（必选）、`expected_epoch`（可选）和 `save_snapshot`（可选；作为查询参数时支持 `true`/`false`/`1`/`0`，非法或未知查询参数返回 400）。清除会保留记录（`cleared: true`）并递增版本号与序号，同时删除已上传的成片文件与三档修图预览 |
| `PUT /edits/{fingerprint}/render` | 由 RawLab 上传修好的 JPEG 成片，查询参数 `version=N`（正整数，必选）与 `full=true\|false`（默认 `true`），请求头须为 `Content-Type: image/jpeg`，正文上限 80 MB、边收边写临时文件并计算 16 位内容编号（`digest`），按“校验临时文件 → 改名为 `renders/ab/<指纹>-<digest>.jpg` → 写入 `previews.db` 的 `edited` / `edited-thumb` / `edited-small`（键为 `<指纹>-<digest>`）→ 更新 `u.renders` → 清理旧文件与旧预览”顺序提交；任一步中断都不会破坏旧图或污染缓存。整理和恢复备份后会对账清理缺失文件的记录及超 1 小时的无主文件与预览。无编辑记录返回 404，版本不符或已清除返回 409，非法/损坏/像素超限图片返回 400，超 80 MB 返回 413。返回 `{"fingerprint", "version", "full", "width", "height", "size", "color", "digest", "created_at"}` |
| `GET /edits/{fingerprint}/snapshots` | 列出该指纹的冲突快照（最多 3 份，新的在前）：`{"snapshots": [{"id", "version", "summary", "created_at"}]}`；没有时返回空列表 |
| `POST /edits/{fingerprint}/snapshots` | 保存一份本地冲突版本作为快照，传 `{"version", "state", "unknown_slices"?, "summary"?}`，返回 201；该指纹还没有编辑记录时返回 404；超过 3 份自动删掉最旧的 |
| `GET /edits/{fingerprint}/snapshots/{snapshot_id}` | 读取指定快照完整内容（含 `fingerprint`、`state`、`unknown_slices`、`summary`） |
| `GET /edits/changes` | 按递增序号分页查询变化，参数 `after`（默认 `0`）和 `limit`（1 到 500，默认 100）。每个指纹只出现一次，每条带 `files: [{"file_id", "photo_id"}]`（当前库里没有对应文件时为空数组）；返回 `{"epoch", "changes": [...], "next_after", "has_more", "latest_seq"}`。文件改名、换位置、硬盘插拔或重建索引都不发新序号，编号随时会变，要用时拿指纹查 `POST /files/lookup` |
| `POST /edits/import` | 首次批量导入，传 `{"items": [{"fingerprint", "state", "unknown_slices"?, "summary"?}]}`（1 到 500 条，整批请求体须控制在 4 MB 以内）。指纹格式正确即写入（不要求文件已在库里），RawLab Photos 里已有记录的（含已清除的）一律跳过不覆盖，返回 `{"imported": [...], "skipped": [...]}` |
| `POST /files/lookup` | 家人仅返回可见文件是否存在 `{"matches":{"指纹":true或false}}`，不返回路径、编号、编辑信息或待处理数。主人按内容指纹批量查照片和文件编号，传 `{"fingerprints": [...], "on_disk"?}`（1 到 1000 个；`on_disk: true` 时再核对文件此刻是否还在磁盘上，刚被删掉、还没重新扫描的不算有，没连上的文件夹仍算有），返回 `{"matches": {"指纹": [{"photo_id", "file_id", "folder_id", "rel_path", "name", "kind", "role", "size"}]}, "pending": 0}`。命中的重复照片自动对应到主照片；`pending` 表示当前还有多少在线文件尚未算出指纹，客户端可据此决定是否稍后再查 |

## 相机时间校正

| 方法与路径 | 说明 |
| --- | --- |
| `GET /photos/{id}/clock` | 返回改这张照片时间时可联动的范围 `{"scopes": [{"scope", "photos"}]}`，`scope` 可取 `day`、`folder` 或 `camera`。手机照片和自带时区的照片返回空列表 |
| `POST /photos/{id}/clock` | 传 `{"taken_at", "scope"}`，`taken_at` 是这张照片真实的当地时间。据此新增一条规则并立即生效，同一范围的旧规则会被替换，同时清除这张照片的手动时间修改。返回更新后的照片详情 |
| `GET /clock-rules` | 返回已保存的时钟校正规则列表 `{"rules": […]}` |
| `PUT /clock-rules` | 传 `{"rules": […]}` 覆盖保存全部规则，最多 1000 条，触发重新计算。每条规则必须包含 `model` 和 `offset_s`，可选 `dir`、`numbers`、`from`、`to` 和 `note`，格式见 `server/pinejay/clock.py` |

## 重复和相似的照片

按内容指纹比对，如果一张照片的所有文件在另一张照片里都能找到，它就会标为多余副本，平时列表不显示，原文件也不会被修改或删除。同一台相机连续拍下的 3 张以上相似照片，前后相隔不超过 3 秒时，也会收成一叠，平时只显示最清楚的一张。聊天软件保存的压缩小图归在原图下方。关闭设置里的 `group_similar` 可以取消连拍和压缩图折叠。在接口里传入 `include_copies=true`、`folder_id` 或 `dir`，以及用户加过星标、放进相册或改过信息的照片都会照常列出。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /copies` | 查询参数 `offset` 大于等于 0，默认 0，参数 `limit` 范围 1 到 200，默认 50。返回 `{"groups": [{"photo", "kept", "copies"}], "total", "photos", "bytes"}`，占空间大的组排在前面。`kept` 和 `copies` 项为 `{"photo_id", "path", "name", "files", "bytes"}` |

## 人物

在设置里开启 `people_enabled` 后，服务端会提取人脸并分组，同一人至少出现 3 张清楚的照片才会形成新分组。人名可以通过 `q` 参数搜到。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /people` | 可传 `hidden=true` 看隐藏人物。返回 `{"people": [{"id", "name", "hidden", "photos", "face_url"}]}`，起过名字的在前，其余按张数降序；头像只从已有预览图的照片里挑选，暂无可用预览时 `face_url` 为 `null` |
| `GET /people/{id}` | 返回单个人物对象 |
| `GET /people/{id}/together` | 返回最常与 `{id}` 同时出现的已命名人物（最多 6 个），按合照张数降序：`{"people": [{"id", "name", "photos", "face_url"}]}`。可重复传 `with` 参数叠加更多人物编号，统计所有选中人物都在同一张照片里的其余同框人物。家人登录时按可见文件夹过滤，隐藏文件夹中的照片不计入张数 |
| `GET /people/{id}/face` | 返回 240 像素见方的 JPEG 头像。传入正确的 `v` 参数时允许长期缓存（`immutable`），支持 `ETag` 和 304，否则不缓存 |
| `PATCH /people/{id}` | 可改 `name` 和 `hidden`。`name` 最多 80 字，传 `null` 清除。如果与其他人物重名，返回 409 `name_taken` 并在 `details.person_id` 给出对方编号 |
| `POST /people/{id}/merge` | 传 `{"person_ids": […]}` 将指定人物并入 `{id}`，名字优先保留 `{id}` 的。返回更新后的人物对象 |
| `POST /people/{id}/remove` | 传 `{"photo_ids": […]}` 标记这些照片里不是这个人，以后不会再自动归入。返回更新后的人物对象 |

## 相册与旅行

相册对象格式为 `{"id", "title", "photos", "not_found", "filters", "cover_photo_id", "cover_url", "cover_chosen", "taken_from", "taken_to", "created_at", "updated_at"}`。`taken_from` 和 `taken_to` 是里面最早和最晚一张照片的拍摄日期（`YYYY-MM-DD`，都没有拍摄时间时为 `null`；家人只按看得到的照片算）。`not_found` 是目前文件缺失或离线的照片数。未指定封面时使用第一张，自动相册返回最新一张且 `filters` 不为 `null`。`cover_url` 是带版本号的封面图地址，没有封面或预览未生成时为 `null`。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /albums` | 返回 `{"albums": […]}` |
| `POST /albums` | 传 `{"title", "photo_ids"?}` 创建普通相册，或传 `{"title", "filters"}` 创建自动相册，返回 201。自动相册的 `filters` 至少包含一个筛选条件且不能含有 `album_id`，也不能手动增减照片、排序或指定封面，否则返回 409 `conflict` |
| `GET /albums/{id}` | 返回单个相册对象 |
| `PATCH /albums/{id}` | 修改 `title`、`description`（最多 5000 字，空值清除，非空时在相册对象中返回）或 `cover_photo_id`。`title` 长度 1 到 200 字，`cover_photo_id` 传 `null` 时恢复自动选封面。自动相册不能改封面 |
| `DELETE /albums/{id}` | 删除相册，不影响照片文件，返回 204 |
| `PUT /albums/order` | 传 `{"album_ids": […]}` 调整相册顺序，列表必须包含全部现有相册，否则返回 409 `conflict` |
| `POST /albums/{id}/photos` | 传 `{"photo_ids"}` 追加到相册末尾，已在相册里的跳过，返回相册对象并附带新加张数 `added` |
| `POST /albums/{id}/photos/remove` | 传 `{"photo_ids"}` 从相册移出，返回更新后的相册对象 |
| `POST /albums/{id}/photos/move` | 传 `{"photo_ids", "before": 照片编号 \| null}` 将照片按给定顺序移动到 `before` 之前，为 `null` 时移到末尾。`before` 不能出现在 `photo_ids` 中 |
| `GET /trips` | 返回 `{"trips": [{"title", "from", "to", "photos", "cover_photo_id", "cover_url"}]}`，最近的在前。识别规则为离开当年常住地 80 公里以上、时间跨度 2 到 60 天且间隔不超过 2 天、带准确日期且总数不少于 8 张。行程照片可用 `GET /photos?date_from=&date_to=` 获取 |

## 分享相册

主人可以为任意普通相册或自动相册生成带 256 位随机串的免登录分享链接（网页入口 `/s/{token}`）。公开接口位于独立的 `/api/v1/shared/{token}…` 路径下，自动附加 `X-Robots-Tag: noindex, nofollow` 与 `Referrer-Policy: no-referrer`，主机名（`Host`）与跨站（`Origin`/`Sec-Fetch-Site`）校验与主接口一致，不放宽。过期、收回或不存在的链接统一返回 404。

| 方法与路径 | 说明 |
| --- | --- |
| `POST /albums/{id}/shares` | 仅主人。传 `{"expires_days": 7 \| 30 \| null, "allow_download": bool, "allow_video": bool}`（默认 7 天、不允许下载原图、不允许播放视频；开启 `allow_download` 自动包含 `allow_video`），返回 `201 {"id", "token", "url", "album_id", "album_title", "allow_download", "allow_video", "created_at", "expires_at", "hidden_photos"}`（`hidden_photos` 为该相册里属于“不给家人看”文件夹的照片张数） |
| `GET /shares` | 仅主人。可选查询参数 `album_id`，返回所有尚未过期的分享链接 `{"shares": […]}`（带 `album_id` 时附 `hidden_photos` 与 `has_videos`） |
| `DELETE /shares/{id}` | 仅主人。立即收回分享链接，返回 204 |
| `GET /shared/{token}` | 免登录。返回 `{"title", "photos", "allow_download", "allow_video"}` |
| `GET /shared/{token}/photos` | 免登录。参数 `cursor` 和 `limit`（1 到 500，默认 100）。每项仅返回 `{"id", "width", "height", "date", "is_video", "color", "small_url", "thumb_url", "preview_url"}`（修过的照片显示修好的图；视频附精简 `video`，未开放视频时仅 `blocked: true` 无播放地址，`original` 仅在允许下载时给出；允许下载时附不含文件名的 `downloads`，有修好全尺寸图时为 `kind: "edited"`，否则为原图，不含附属文件），不返回路径、文件名、定位、地名、人名、说明和相机 |
| `GET /shared/{token}/photos/{id}/small`、`thumb`、`preview` | 免登录。每次核对链接有效且照片此刻仍在该相册内；修过的照片返回修好的预览；预览图不含 EXIF/GPS 定位信息，不设长期 `immutable` 缓存 |
| `GET /shared/{token}/photos/{id}/video` | 免登录。每次核对链接与相册归属；未开放视频返回 403，`source=original` 仅在开启 `allow_download` 时允许（否则 403），支持 `part` 与 `Range` 分段播放 |
| `GET /shared/{token}/files/{id}` | 免登录。仅当该分享开启 `allow_download`、文件所属照片仍在相册内且非附属文件（`.SRT`/`.XML`/`.XMP`/`thumb`/`proxy` 一律 404）时允许下载（未开启返回 403）；有修好全尺寸图时优先返回修好的 JPEG，否则返回原图；下载文件名使用 `photo-{id}.ext` / `video-{id}.ext`，不暴露原文件名 |

## 照片文件夹

文件夹 `status` 可取 `pending`、`online`、`offline` 和 `suspicious`。一次扫描发现文件减少一半以上且原有文件不少于 20 个时标记为 `suspicious`。`offline` 和 `suspicious` 状态下都保留原有照片记录，不当作删除处理，具体说明见 `message`。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /folders` | 返回 `{"folders": [{"id", "path", "name", "exclude", "family_hidden", "added_at", "photos", "has_videos", "cover_photo_id", "cover_thumb_url", "status", "message", "scanned_at"}]}`（家人访问时不返回 `path`、`exclude`、`family_hidden`、`message` 且过滤掉隐藏文件夹） |
| `POST /folders` | 传 `{"path", "name"?, "exclude"?}` 添加文件夹并自动开始扫描，返回 201。`exclude` 是不收录的相对子路径列表 |
| `PATCH /folders/{id}` | 修改 `path`、`name`、`exclude` 或 `family_hidden`（布尔值，是否不给家人看），并触发扫描 |
| `POST /folders/{id}/check` | 传 `{"path"}`，核对新位置里有没有原来登记的文件，不修改任何数据。从已有文件均匀抽最多 50 个比对相对路径和大小（不跟随软链接），返回 `{"checked", "found", "missing"}`（`missing` 最多列 5 个）。路径不存在、包含数据目录或与其他文件夹重叠时按添加文件夹的规则报错 |
| `POST /folders/{id}/exclude` | 传 `{"path"}`（完整路径），服务端解析真实路径并校验在该文件夹之下后加入 `exclude`，触发扫描并返回更新后的文件夹 |
| `DELETE /folders/{id}` | 从 RawLab Photos 中移除文件夹，不碰磁盘文件，保留星标和相册记录，返回 204 |
| `GET /folders/browse` | 传查询参数 `path`，列出服务端该目录下的子目录，用于 NAS 版网页选择文件夹；传 `parent=true` 时从 `path` 最近一个还存在的上级目录开始。桌面版用 `window.pinejayDesktop.chooseFolder()` |
| `POST /folders/compare` | 启动两个文件夹的只读内容比较，返回 202。`left` 和 `right` 各传 `{"folder_id", "dir"}` 或 `{"path"}`。两边为同一文件夹或互相包含时返回 400；已有任务运行时返回 409 |
| `GET /folders/compare` | 查询当前或最近一次比较任务的状态、进度与统计（`only_left`、`only_right`、`different_path`、`same_path`、`unreadable`），结果只保存在内存中 |
| `POST /folders/compare/cancel` | 取消正在进行的文件夹比较 |
| `GET /folders/compare/items` | 分页返回比较明细；查询参数 `group`（`only_left` / `only_right` / `unreadable`）、`offset`、`limit`（默认 200，最大 5000） |
| `GET /folders/compare/csv` | 下载带 UTF-8 BOM 的比较结果 CSV |
| `GET /folders/{id}/children` | 按层级列出已添加的照片文件夹某一层下的直接子文件夹，不查磁盘（离线文件夹照常返回）。可选查询参数 `dir`（相对子目录，兼容 Windows `\`，默认空字符串表示根目录）和 `media`（`photo` 或 `video`）。返回 `{"folder_id", "dir", "status", "photos", "direct_photos", "has_videos", "children": [{"name", "dir", "photos", "direct_photos", "has_children", "has_videos", "cover_photo_id", "cover_thumb_url"}]}`，张数含该层及更深层的全部条目（按文件夹规则包含重复和连拍副张），不含 `exclude` 排除的子目录 |

## 上传照片

主人先用 `PATCH /settings` 选一个可写的收件箱（`inbox_folder_id`）。主人和有 `upload` 权限的家人可以逐个文件上传。家人查重只检查可见文件夹，收件箱隐藏和未设置均返回 409 `inbox_not_set`。存入前再次检查家人会话、权限和收件箱。

`PUT /uploads?batch=2026-12-26 20.30.45&name=IMG_0001.HEIC&modified=1766752245000`

- 请求头为 `Content-Type: application/octet-stream`，正文就是文件内容，单个文件上限 8 GB。
- `batch` 必填，格式固定为 `年-月-日 时.分.秒`。每一批照片存进收件箱里以它命名的文件夹，同一批的请求都传同一个值，重试时也不变。
- `name` 必填。只取最后一段，去掉各系统不允许的字符，扩展名必须是 RawLab Photos 支持的照片或视频格式。同名的不覆盖，改存为 `IMG_0001 (2).HEIC`；RAW 和同名的 JPEG 或 HEIC 保留原名，配成一张。
- `modified` 可选，文件修改时间的毫秒时间戳，晚于现在的不理。没有拍摄参数的照片靠它推测时间。

存好时返回 `{"status": "saved", "folder_id", "dir", "name"}`，`dir` 和 `name` 是实际存放的位置；库里已有相同内容时不保存，返回 `{"status": "exists"}`；iPhone 由 HEIC 转成的 JPEG，库里有同名、同机型、同一秒拍的 HEIC 且画面几乎没有差别时也一样。中途断开、出错或超限都不留下半截文件。磁盘空间不够（存完后剩余会少于 1 GB）返回 507 `disk_full`，文件夹没连上返回 503 `folder_offline`，不能写返回 409 `folder_not_writable`，没设收件箱返回 409 `inbox_not_set`。

上传前可以先算好指纹，用 `POST /files/lookup`（带上 `on_disk: true`）查哪些已经有了，不用白传。指纹是 16 字节的 BLAKE2b，内容依次为十进制的文件字节数、一个英文冒号和文件数据；大于 256 KB 的文件只取三段各 64 KB：开头、从 `(字节数 - 65536) // 2` 开始的一段、结尾。上传不会自动触发扫描，传完后调用 `POST /scan`，照片才会马上出现。

## 扫描进度与失败重试

`GET /scan` 返回当前整理状态，界面轮询间隔在忙时为 2 秒：

```json
{
  "running": true,
  "stage": "preview",
  "folder_id": null,
  "started_at": "…",
  "last_finished": null,
  "next_scan_at": null,
  "disk_low": false,
  "video": {"running": false, "stage": null, "started_at": null},
  "progress": {
    "photos": 5000,
    "identify": {"done": 5000, "total": 5000, "failed": 0, "enabled": true},
    "meta": {},
    "preview": {},
    "embed": {},
    "vision": {},
    "people": {},
    "adjust": {},
    "small": {"failed": 0}
  },
  "insight": {
    "running": false,
    "stage": null,
    "paused": false,
    "waiting_for_model": null,
    "people_problem": null,
    "semantic_problem": null,
    "preview_problem": null,
    "semantic_download": null,
    "semantic_device": null
  },
  "relief": {"top": 0, "download": null, "problem": null}
}
```

文件整理线 `stage` 依次为 `scan`、`identify`、`meta`、`preview`、`similar` 和 `finish`。分析线 `insight.stage` 依次为 `preview_migrate`（仅存在旧版 `previews/` 目录时）、`adjust`、`people`、`embed`、`vision` 和 `geo`。照片刚扫描到时就会出现在列表里，缩略图随后补上。

- `disk_low` 为 `true` 表示数据目录所在硬盘剩余不到 1 GB，后台整理（扫描、预览、分析、地形下载和小视频）已自动暂停以留出空间给用户操作；空间恢复后约 1 分钟内自动继续。
- `insight.preview_problem` 是后台转换旧预览图或做 4K 预览图时遇到的环境问题（如剩余空间不足 5 GB 无法生成 4K 预览，或低于旧预览转换所需的空间门槛），正常时为 `null`；剩余不到 1 GB 触发 `disk_low` 时后台整理已整体暂停，不会进入这两步。

- `relief` 是地图的地形：`top` 同 `GET /photos/map` 的 `relief`；`download` 在下载时为 `{"done", "total"}`，单位是字节，其余时候为 `null`；`problem` 是下载不了的原因，每隔 10 分钟自动重试。
- `progress.embed` 只数当前选用的模型看过的照片，刚换模型时从 0 开始。
- `insight.semantic_problem` 是找图模型下载不了、存不下或打不开的原因，换模型期间 `features.semantic_search` 为 `ready` 时也可能有。
- `insight.semantic_download` 在下载找图模型时为 `{"done", "total"}`，单位是字节，其余时候为 `null`。
- `insight.semantic_device` 是分析画面用的处理器还是显卡，格式为 `{"on": "gpu" | "cpu", "reason"}`，程序启动后还没分析过照片时为 `null`。`on` 为 `cpu` 时 `reason` 说明原因：

| `reason` | 含义 |
| --- | --- |
| `no_gpu_support` | 安装的不是显卡版 |
| `standard_model` | 标准模型不用显卡 |
| `no_usable_gpu` | 没有找到能用的显卡 |
| `gpu_failed` | 显卡内存不够或出错，先用处理器，过一会儿再试 |

| 方法与路径 | 说明 |
| --- | --- |
| `GET /scan` | 查询当前整理状态和各步骤进度 |
| `POST /scan` | 立即触发一轮扫描，返回 202。仅主人可以传入 `{"accept_missing": [文件夹编号]}` 表示确认 `suspicious` 或变空文件夹里的照片确实已被删除 |
| `POST /scan/stop` | 停止当前文件扫描，已处理的结果保留，返回 202 |
| `GET /scan/reports` | 返回最近 10 次有变化的扫描报告摘要 `{"reports": [{"id", "created_at", "initial", "counts", "omitted", "omitted_total"}]}`。`counts` 按 `added` / `moved` / `missing` 分组，每组分别统计 `raw`、`jpeg`、`video`、`total` |
| `GET /scan/reports/{id}` | 返回单次扫描变化明细；支持查询参数 `change`（`added` / `moved` / `missing`）、`offset`、`limit`（默认 200，最大 5000）。首次扫描文件夹只记数量不逐条列；单次最多保留 5000 条，`omitted` 标出未列出的数量 |
| `GET /problems` | 查询参数 `limit` 范围 1 到 1000，默认 100。返回 `{"problems": [{"photo_id", "stage", "attempts", "message", "updated_at", "folder_id", "rel_path"}], "total"}` |
| `POST /problems/retry` | 可传 `{"stage"}`，可选值为 `identify`、`meta`、`preview`、`similar`、`adjust`、`people`、`embed`、`vision` 或 `small`（没能生成的小视频）。清除失败记录并重试，返回 `{"cleared": n}`。同一照片在同一步失败 3 次后不再自动重试 |

## 小视频

给浏览器放不动的视频（没有相机小副本、原片又不能直接播的）提前生成 720p：H.264 8 位 4:2:0、长边 1280、码率约 4 Mbps 封顶、AAC 立体声、`+faststart`，帧率高于 30 的降到 30，旋转写正，HDR（PQ、HLG）转成普通色彩，不带定位和其他元数据。按内容指纹存在数据目录的 `small/` 下，同一份内容只做一次，挪位置、改名都不用重做；不进每日备份，删了可以随时重做。后台一次只做一个，扫描、预览、读视频信息和看图模型有活时让路；暂停立刻停下，没做完的那个以后重来。失败（坏文件、半截文件、超时）记进 `GET /problems`（`stage` 为 `small`），不自动重试。都只允许主人。

| 接口 | 说明 |
| --- | --- |
| `GET /small-videos` | 返回 `{"available", "paused", "limit_gb", "used_bytes", "free_bytes", "folder", "state", "folders"}`。`state.state` 为 `working`（附 `name`、`progress` 0~1、`started_at`）、`idle`、`paused`、`busy`（在让路）、`full`（到容量上限）、`disk`（数据目录所在磁盘剩余不到 5 GB）、`offline`（要做的都在没连上的文件夹里）、`unavailable`（没有 ffmpeg）；`folders` 每项 `{"folder_id", "dir", "name", "total", "done", "failed", "unread", "bytes"}`，`unread` 为还没读出信息、暂时判断不了的视频数 |
| `GET /small-videos/estimate` | 参数 `folder_id`、`dir`（相对路径，空为整个照片文件夹）、`measure=true`（可选）。返回 `{"videos", "done", "unread", "duration", "bytes", "seconds", "selected"}`：还要生成多少个、总时长（秒）、按 4 Mbps 估的空间（字节）；带 `measure=true` 时用其中最长的视频实测 10 秒，`seconds` 为按这台机器速度估的总耗时，测不了为 `null` |
| `POST /small-videos/folders` | 传 `{"folder_id", "dir"}` 选一个文件夹（含下级，以后新增的视频也自动排队）；已被上级包含时不变，选上级时并掉已选的下级。返回同 `GET /small-videos` |
| `POST /small-videos/folders/remove` | 传 `{"folder_id", "dir"}`（须与已选的一致，否则 404）取消这个文件夹，并删掉只属于它的小视频 |
| `POST /small-videos/clear` | 删掉全部小视频并取消所有已选的文件夹 |

暂停和容量上限用 `PATCH /settings` 的 `small_video_paused`、`small_video_limit_gb`。

## 设置与备份

`GET /settings` 读取全部设置，`PATCH /settings` 只提交要修改的字段。

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `scan_interval_minutes` | `30` | 自动扫描间隔分钟数，可设 `0` 关闭或 `5` 到 `10080` |
| `home_timezone` | `""` | 家里时区名称，如 `Asia/Shanghai`，空字符串表示使用服务端所在时区 |
| `camera_clock` | `"local"` | `"local"` 表示相机时钟为当地时间，`"home"` 表示相机保持家里时间，外出时按手机照片换算 |
| `analysis_paused` | `false` | 暂停后台看画面、人物识别、视觉描述和自动修图，浏览和扫描照常 |
| `auto_adjust` | `false` | 自动用 RawLab 为 RAW 生成调整后的预览 |
| `adjust_url` | `""` | 修图服务的地址，以 `http://` 或 `https://` 开头，有几台就用空格隔开，共用一个密钥。填了就由那些机器跑 RawLab，空字符串表示用这台机器上的。安装方法见 [install.md](install.md) |
| `adjust_key` | `""` | 修图服务的密钥，只写不读，读取接口返回布尔字段 `adjust_key_set`。更换服务地址时自动清空 |
| `people_enabled` | `false` | 在本地识别并分组人物 |
| `group_similar` | `true` | 收拢连拍照片和聊天压缩图 |
| `tuck_screenshots` | `true` | 自动归档手机截图、证件和单据，不出现在照片墙、时间线、地图、旅行、人物和总张数里（文件夹、相册与搜索照常可见）；关闭后全部混在一起 |
| `small_video_dirs` | `[]` | 生成小视频的文件夹 `[{"folder_id", "dir"}]`，建议用 `POST /small-videos/folders` 修改 |
| `small_video_limit_gb` | `50` | 小视频最多占多少 GB（1 到 100000），满了就停下，不自动删已有的 |
| `small_video_paused` | `false` | 暂停生成小视频，正在生成的立刻停下 |
| `semantic_enabled` | `false` | 开启本地“用一句话找图”和找相似功能。下载期间 `features.semantic_search` 为 `preparing` |
| `map_relief` | `"auto"` | 地图上的地形。`"auto"` 有图块就画，没有也不下载；`"on"` 没有就下载，约 57 MB；`"off"` 不画，已有的图块留着 |
| `semantic_model` | `"standard"` | 找图用的模型。`"standard"` 约 191 MB，`"accurate"` 约 1.6 GB，找得更全也更准，显卡版可以用 NVIDIA 显卡。更换后全部照片重新分析一遍，分析过的张数赶上原来之前，搜索仍用原来的结果 |
| `vision_enabled` | `false` | 开启兼容 OpenAI 接口的视觉模型标注 |
| `vision_base_url` | `""` | 视觉模型服务地址，以 `http://` 或 `https://` 开头，写到 `/v1` 为止 |
| `vision_model` | `""` | 使用的模型名称 |
| `vision_api_key` | `""` | 只写不读，读取接口返回布尔字段 `vision_api_key_set`。更换服务地址时自动清空 |
| `vision_concurrency` | `2` | 并发请求数，范围 1 到 32 |
| `vision_timeout` | `300.0` | 单次请求超时秒数，范围 5 到 3600 |
| `vision_extra_body` | `{}` | 附加在请求体里的 JSON 对象 |
| `guess_places` | `false` | 让视觉模型推测没有定位的照片的拍摄地点 |
| `todo_album_id` | `null` | 待修清单对应的普通相册编号，传 `null` 取消指定。不能选自动相册（返回 409），相册不存在返回 404，相册被删除时自动变回 `null` |
| `inbox_folder_id` | `null` | 收件箱对应的照片文件夹编号，传 `null` 关闭上传。设置时会当场试写一次，不能写返回 409 `folder_not_writable`，文件夹没连上返回 400 `folder_not_found`，编号不存在返回 404；文件夹被移除时自动变回 `null` |

`GET /settings` 还会返回只读字段 `vision_remote` 和 `vision_upload_consent`。当 `vision_base_url` 不在本机或局域网内时 `vision_remote` 为 `true`。首次启用这样的外部模型时，如果尚未确认过，接口会返回 409 `upload_consent_required` 并在 `details.host` 给出主机名。界面提示用户照片会离开本地网络并获得同意后，在 `PATCH /settings` 请求里带上 `"vision_upload_consent": true` 重新提交。同意记录仅对当前主机名有效，换主机需要重新同意。

| 方法与路径 | 说明 |
| --- | --- |
| `POST /settings/vision/test` | 使用已保存的 `vision_base_url` 和密钥请求模型列表，返回 `{"models": […]}`。传入 `{"model": "名称"}` 时改为发一张纯色小图试用这个模型。失败时返回 502 `model_unreachable`，`details.reason` 为 `certificate`、`refused`、`not_found`、`busy`、`timeout`、`no_answer` 或 `rejected` |
| `POST /settings/adjust/test` | 问修图服务能不能用，返回 `{"parallel"}`，即最多同时修几张，填了几台时是合计。可传还没保存的 `adjust_url`、`adjust_key` 先试，不传就用已保存的。失败时返回 502 `adjust_unreachable`，`details.reason` 为 `refused`、`not_found`、`timeout`、`no_answer`、`outdated`（服务和这边的版本不一样）或服务自己给的错误代码；填了几台时，`details.host` 是不能用的那一台 |
| `GET /backups` | 返回备份目录路径、已有备份文件列表和本次运行最近一次恢复结果 `{"folder", "backups": [{"name", "size"}], "last_restore": {"id", "name", "ok", "reason", "at"} \| null}`（`reason` 成功时为 `null`，失败时为 `disk_full`、`bad_backup`、`newer_version`、`missing` 或 `failed`） |
| `POST /backups` | 立即备份 `user.db`，返回 `201 {"name"}` |
| `POST /backups/restore` | 仅主人。传 `{"name"}`（必须是 `GET /backups` 列出的文件名，不能含路径）。校验备份完好且版本不比当前程序新（否则返回 409）后写待办文件，返回 `202 {"name", "id"}`，随后服务自动停下并用同一端口与令牌重启。恢复前会先把现在的 `user.db` 另存一份；只把备份里的星标、相册、人物、手动修正和 `todo_album_id` 合并回当前库，保持现在的文件夹、登录会话、家人角色、密码与其他设置不变，收回的分享不复活，现有 RawLab 修图保留并补回备份里独有的记录（新 `seq` 顺延）。结果记在 `GET /backups` 的 `last_restore` |
| `GET /backups/export` | 流式打包导出全部整理结果（`application/zip`，不落盘大临时文件）：含带 BOM 的 `照片.csv`、`相册.csv`、整理过照片的 `xmp/` 附属文件（仅写入用户改过的时间与地点）以及 `说明.txt` |
| `POST /updates/check` | 仅主人。向 `api.github.com/repos/dancancer/rawlab-photos/releases` 查询正式版（`v数字.数字.数字`，跳过草稿和预发布；10 秒超时，请求只带通用程序名）。返回 `{"current", "status": "up_to_date" \| "update_available" \| "no_releases", "latest": "x.y.z" \| null, "url": "https://github.com/dancancer/rawlab-photos/releases/tag/v…" \| null}`。连不上、超时、被限流或内容无法识别时返回 502 `update_check_failed` |

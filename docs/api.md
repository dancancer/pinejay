# Pinejay API v1

所有接口都在 `/api/v1` 下，收发 JSON（UTF-8）。网页界面、桌面版和以后的手机 App 共用。接口只会增加字段，不会改变或删除已有字段；要做不兼容的改动时另开 `/api/v2`。

## 登录

服务端有两种方式，用 `GET /session` 查询：

- `token`：桌面版和本机使用。每次启动生成随机令牌，打开 `/open?token=…` 换成 Cookie 并跳到首页，界面不用处理登录。
- `password`：NAS 版。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /session` | 免登录。`{"authenticated": bool, "mode": "token" \| "password"}` |
| `POST /session` | 免登录。`{"password": "…"}`，成功后设置 HttpOnly Cookie，30 天，使用中自动顺延 |
| `POST /session` 带 `"device": "名称"` | 给 App 用：不设 Cookie，返回 201 `{"token": "…"}`，不过期，可撤销 |
| `DELETE /session` | 退出当前会话 |
| `PUT /password` | `{"current", "new"}`，至少 8 个字符。其他设备全部退出，当前浏览器换成新会话 |
| `GET /tokens`、`POST /tokens` `{"name"}`、`DELETE /tokens/{id}` | 管理长期令牌（App、AI 助手）。令牌只在创建时返回一次 |
| `GET /health` | 免登录。`{"status": "ok"}` |

App 用 `Authorization: Bearer 令牌`。浏览器用 Cookie，修改类请求（POST、PUT、PATCH、DELETE）必须来自同一网站，浏览器自动带上的 `Origin` 就是依据；带内容的请求要设 `Content-Type: application/json`。

连续输错 5 次后锁定该来源，从 30 秒起逐次翻倍，最长 15 分钟。返回 429 `too_many_attempts`，`details.retry_after` 是剩余秒数。

## 语言

地名和旅行标题按请求头 `Accept-Language` 里排第一的语言给：`zh` 开头或没写为中文，其他为英文；没有英文名的（比如用户自己写的）保持原样。搜索和 `place` 筛选两种文字都认。

## 错误

```json
{"error": {"code": "invalid_parameter", "message": "iso_min：值不对", "details": {"parameter": "iso_min"}}}
```

界面按 `code` 翻译，`message` 是中文兜底说明。

| HTTP | code |
| --- | --- |
| 400 | `invalid_request`、`invalid_parameter`、`invalid_cursor`、`invalid_setting`、`weak_password`、`folder_not_found`、`folder_contains_data` |
| 401 | `not_authenticated`、`wrong_password` |
| 403 | `cross_site_request` |
| 404 | `not_found`、`photo_not_ready`（小图还没生成） |
| 405、413、415 | `method_not_allowed`、`request_too_large`（上限 4 MB）、`unsupported_media_type` |
| 409 | `conflict`、`folder_overlaps`、`semantic_unavailable`、`photo_not_ready`、`upload_consent_required` |
| 421 | `host_not_allowed`：用了没有登记的域名访问 |
| 429 | `too_many_attempts` |
| 500、502 | `internal_error`、`model_unreachable` |

## 自带的与推测的

凡是可能不准的信息都写明来源，`inferred: true` 表示是推测或自动校正的，界面应区别显示并允许修改。

时间 `taken.source`：

| 值 | 含义 | inferred |
| --- | --- | --- |
| `camera` | 照片里记录的拍摄时间 | 否 |
| `manual` | 用户改的 | 否 |
| `clock` | 相机时钟不准，按规则校正 | 是 |
| `zone` | 相机是家里的时间，已换成当地时间 | 是 |
| `folder` | 从文件夹名里的日期得来，时分秒无意义 | 是 |
| `file` | 只有文件日期；刚扫描到、还没读拍摄信息的照片也暂时是它 | 是 |

地点 `place.source`：`gps` 照片自带；`manual` 用户填写；`nearby`（推测）借用两小时内另一张照片的位置；`model`（推测）视觉模型看图判断，可能只到省或国家。`name_inferred: true` 表示坐标准确、但地名是推测的。

描述 `description.source`：`model`（推测）或 `manual`。

时间一律是**拍摄地当地时间**，不带时区，如 `2024-05-01T18:30:00`。其余时间（`added_at` 等）带时区。

## 照片

### `GET /photos`

返回一页照片：

```json
{
  "photos": [{
    "id": 42, "taken": {"at": "2024-05-01T18:30:00", "source": "camera", "inferred": false},
    "width": 1600, "height": 1067, "starred": false, "available": true, "has_raw": true,
    "description": "窗台上的猫", "place_name": "杭州", "place_inferred": false, "adjusted": false, "thumb_url": "/api/v1/photos/42/thumb?view=original&v=…", "preview_url": "/api/v1/photos/42/preview?view=original&v=…"
  }],
  "next_cursor": "…",
  "total": 1234
}
```

- `width`、`height` 已按方向转正，用来在图片加载前排版。生成预览后是预览图的尺寸，之前是原片尺寸，都不知道时为 `null`。只用比例，不要当作原片分辨率（原片分辨率在详情的 `camera` 里）。
- `thumb_url`、`preview_url` 直接使用，不要自己拼：网址里带内容指纹，照片变了网址跟着变。还没生成时为 `null`。
- `place_name` 是最具体的一级地名（市、省或国家），不知道时为 `null`；`place_inferred` 表示地名是推测的。
- `available: false` 表示所在文件夹没连上（如移动硬盘没插）。小图照常可看。
- `total` 只在第一页给出。
- `next_cursor` 原样传给下一次的 `cursor`，其他参数保持不变；为 `null` 表示到底了。

| 参数 | 说明 |
| --- | --- |
| `limit` | 1~500，默认 100 |
| `cursor` | 上一页的 `next_cursor` |
| `sort` | `newest`（默认）、`oldest`、`added` 最近新增、`best` 美观分、`album` 相册里的顺序（要带 `album_id`） |
| `semantic` | 一句话描述画面，按相似程度排序，忽略 `sort`；每张多一个 `score`。不够像的不列出，第一页的 `less_similar` 是它们的张数 |
| `loose` | `true` 时与 `semantic` 一起用，不够像的也列出来 |
| `similar_to` | 照片编号，找相似的 |

筛选参数，全部取交集。`timeline` 和 `map` 也支持同样的参数：

| 参数 | 说明 |
| --- | --- |
| `q` / `exclude` | 关键词，空格分隔，每个都要（不要）出现在描述、标签、相机、镜头、地点、目录或文件名里 |
| `month` / `year` | `2024-05` / `2024` |
| `date_from` / `date_to` | `YYYY-MM-DD`，含当天 |
| `added_since` | 入库日期不早于 |
| `starred` / `has_raw` / `has_place` / `available` / `hide_defects` | `true` 或 `false` |
| `album_id` / `folder_id` / `dir` | 相册、照片文件夹、文件夹内的目录 |
| `person_id` | 有这个人物的照片 |
| `include_copies` | `true` 时连完全相同的多余几份也列出来。默认不列；指定了 `folder_id` 或 `dir`，或用户给它打过星、放进过相册时照常列出 |
| `camera` / `lens` | 完整名称，取自 `facets` |
| `iso_min` `iso_max` `aperture_max` `focal_min` `focal_max` `shutter_min` `shutter_max` | 等效焦距用毫米，快门用秒 |
| `formats` | 扩展名，可重复，任一即可 |
| `place` | 国家、省或市名，空格分隔需全部命中 |
| `place_source` | 可重复，任一即可 |
| `bbox` | `南,西,北,东`；西大于东表示跨 180° 经线 |
| `scene` `lighting` `traits` `color_mood` | 可重复，每个都要具备；取值见 `facets.tags` |
| `people` `time_of_day` `weather` | 可重复，任一即可 |
| `min_aesthetic` | 1~5 |

不认识的参数会报错，不会被悄悄忽略。

### `GET /photos/timeline`

`{"total": n, "months": [{"month": "2024-05", "count": 320}, …]}`，新的在前。

大库滚动的建议做法：先取时间轴，按每月张数预留高度；滚到哪个月再用 `month=` 分页取那个月。

### `GET /photos/{id}`

列表里的全部字段，另加 `added_at`、`place`、`camera`（机身、镜头、参数）、`tags`（模型给的标签，没有看过时为 `null`）、`folder`、`files`、`album_ids`、`problems`。`adjustment` 是自动修图的改动：`{"keep_original", "changes": [{"field", "value"}]}`，没有修过、不需要修或开关关着时为 `null`。`people` 是画面里认出的人物 `[{"id", "name"}]`，从左到右。与列表不同的是 `description` 为 `{"text", "source", "inferred"}` 或 `null`；`taken` 多出 `camera_at`（相机原始时间）和 `automatic_at`（撤销手动修改后会恢复成的时间）。

### `PATCH /photos/{id}`

只传要改的字段，返回改后的详情。

| 字段 | 值 |
| --- | --- |
| `starred` | `true` / `false` |
| `taken_at` | 当地时间 `YYYY-MM-DDTHH:MM[:SS]` 或 `YYYY-MM-DD`；`null` 撤销修改 |
| `place` | `{"lat", "lon"}` 和/或 `{"country", "province", "city"}`；`null` 撤销修改 |
| `description` | 文字；`null` 或空撤销修改 |
| `keep_original` | `true` 这张用原片，`false` 用自动修图的结果 |

都只记在 Pinejay 里，不写进照片文件。

### 相机时间不准

| 方法与路径 | 说明 |
| --- | --- |
| `GET /photos/{id}/clock` | 改这张照片的时间时还能一起改哪些：`{"scopes": [{"scope", "photos"}]}`，`scope` 为 `day`（同一台相机、相机记录为同一天）、`folder`（同一文件夹及其子文件夹）、`camera`（全部）。手机照片和写明时区的照片本来就准，返回空 |
| `POST /photos/{id}/clock` | `{"taken_at", "scope"}`，`taken_at` 是这张照片真实的当地时间。据此加一条时钟规则，返回这张照片的详情；同一范围再改一次是替换。规则可用 `PUT /clock-rules` 去掉 |

### 重复照片

一张照片的所有文件在另一张里都有（按内容比对，与文件名和位置无关），就算多余的一份，平时不列出。文件不会被改动或删除。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /copies?offset=&limit=` | `{"groups": [{"photo", "kept", "copies"}], "total", "photos", "bytes"}`，占空间大的在前。`total` 是组数，`photos` 和 `bytes` 是多余的张数和大小；`kept` 与 `copies` 的每一项是 `{"photo_id", "path", "name", "files", "bytes"}` |

连拍（同一台相机几秒内接连拍的相似照片，3 张以上）平时只列最清楚的一张，它的 `burst` 是这一叠的张数，其余照片为 0；聊天软件压缩过的小图归在原图下面，也不单独列出。规则与完全相同的照片一样：`include_copies=true`、看文件夹、用户动过的都照常列出。详情里 `similar.burst` 是整叠照片（按时间），`similar.small` 是压缩过的那些放在哪。设置项 `group_similar` 可以关掉。

单张照片的详情里 `copies` 是与它相同的其他几份；`GET /library` 的 `copies` 是多余的张数，`photos` 不含它们。

### 人物

自动把像同一个人的脸归成一组，至少三张清楚的照片才成组。设置里的 `people_enabled` 开启后才会找。人名也能用 `q` 搜到。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /people?hidden=` | `{"people": [{"id", "name", "hidden", "photos", "face_url"}]}`，起过名的在前，其余按张数；`hidden=true` 看隐藏的 |
| `GET /people/{id}`、`/people/{id}/face` | 单个人物；头像 JPEG |
| `PATCH /people/{id}` | `name`（`null` 去掉名字）、`hidden`。与别人重名时返回 409 `name_taken`，`details.person_id` 是那个人，可接着合并 |
| `POST /people/{id}/merge` | `{"person_ids": […]}`，把这些人并进来，名字优先用 `{id}` 的 |
| `POST /people/{id}/remove` | `{"photo_ids": […]}`，这些照片里的不是这个人，以后也不会自动归回来 |

### 其他

| 方法与路径 | 说明 |
| --- | --- |
| `POST /photos/star` | `{"photo_ids": […], "starred": bool}`，最多 10000 张，要么全部生效要么都不生效 |
| `GET /photos/{id}/thumb`、`/preview` | JPEG，长边 480 / 1600。带正确的 `v` 时可一直缓存；也支持 ETag。`view=original` / `adjusted` 指定要原来的还是自动修过的，不带则给当前应显示的那张 |
| `GET /photos/map` | 筛选参数另加 `zoom`（0~19）和 `view`（当前可见范围，格式同 `bbox`）。返回按屏幕距离合并的点：`count`、`lat`、`lon`、`inferred`、`photo_id`（代表照片）、`bbox`（传给 `GET /photos` 取这一处的照片） |
| `GET /photos/facets` | 全库的相机、镜头、年份、格式、地点、标签及张数 |

照片编号在 `library.db` 重建后会变，文件搬动后也可能变，不要长期保存在客户端。

## 相册

相册对象：`{"id", "title", "photos", "not_found", "cover_photo_id", "cover_chosen", "created_at", "updated_at"}`。`not_found` 是目前找不到文件的张数，文件回来后自动恢复。没有指定封面时用第一张。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /albums` | `{"albums": […]}` |
| `POST /albums` | `{"title", "photo_ids"?}`；或 `{"title", "filters"}` 建自动相册：`filters` 是一组 `GET /photos` 的筛选条件（不能用 `album_id`），符合条件的照片随时自动出现，不能手动增减、排序或选封面（409 `conflict`）。`GET /photos?album_id=` 等照常可用 |
| `GET /trips` | `{"trips": [{"title", "from", "to", "photos", "cover_photo_id"}]}`，近的在前。按时间和地点自动认出：离当年常住的地方 80 公里以上、连着两天以上。照片用 `GET /photos?date_from=&date_to=` 取 |
| `GET` / `PATCH` / `DELETE /albums/{id}` | 可改 `title`、`cover_photo_id`（`null` 恢复自动）。删除相册不影响照片 |
| `PUT /albums/order` | `{"album_ids": […]}`，要包含全部相册 |
| `POST /albums/{id}/photos` | `{"photo_ids"}` 加到末尾，已有的跳过；返回里的 `added` 是新加张数 |
| `POST /albums/{id}/photos/remove` | `{"photo_ids"}` |
| `POST /albums/{id}/photos/move` | `{"photo_ids", "before": 照片编号或 null}`，按给定顺序挪到某张之前，`null` 为末尾 |

相册里的照片用 `GET /photos?album_id=…&sort=album` 取。

## 照片文件夹

`status`：`pending` 还没扫描、`online`、`offline` 没连上、`suspicious` 一次少了一半以上文件。后两种情况下原有照片都保留，不当成删除，`message` 里有说明。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /folders` | `{"folders": [{"id", "path", "name", "exclude", "photos", "status", "message", …}]}` |
| `POST /folders` | `{"path", "name"?, "exclude"?}`，加完自动开始扫描。`exclude` 是不收录的子目录 |
| `PATCH /folders/{id}` | 可改 `path`（换了盘符或挂载位置）、`name`、`exclude` |
| `DELETE /folders/{id}` | 只从 Pinejay 里移除，不碰文件。星标和相册保留，重新添加后接回 |
| `GET /folders/browse?path=` | 列出服务端的子目录，NAS 版选文件夹用。桌面版用 `window.pinejayDesktop.chooseFolder()` |

## 扫描与进度

| 方法与路径 | 说明 |
| --- | --- |
| `GET /scan` | 当前状态，可每两秒轮询一次 |
| `POST /scan` | 立即开始，返回 202。`{"accept_missing": [文件夹编号]}` 表示用户确认了 `suspicious` 或变空的文件夹里的照片确实删了 |
| `POST /scan/stop` | 停下这一轮，已处理的保留 |
| `GET /problems` | 处理失败的照片和原因 |
| `POST /problems/retry` | `{"stage"?}` 清除失败记录并重试；同一步失败 3 次后不再自动重试 |

```json
{
  "running": true, "stage": "preview", "folder_id": null, "started_at": "…", "last_finished": null, "next_scan_at": null,
  "progress": {"photos": 5000, "identify": {"done": 4200, "total": 5000, "failed": 0, "enabled": true}, "meta": {}, "preview": {}, "embed": {}, "vision": {}, "adjust": {}, "people": {}},
  "insight": {"running": false, "stage": null, "paused": false, "waiting_for_model": null}
}
```

`stage` 依次为 `scan` 找文件、`identify` 认内容、`meta` 读拍摄信息、`preview` 做小图、`finish` 收尾；`insight.stage` 为 `embed`、`vision`、`geo`。照片一扫描到就会出现在列表里，小图随后补上。

## 设置

`GET /settings`、`PATCH /settings`（只传要改的）。

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `scan_interval_minutes` | 30 | 自动扫描间隔，0 关闭，或 5~10080 |
| `home_timezone` | `""` | 如 `Europe/Berlin`；空为服务端所在时区 |
| `camera_clock` | `local` | `home` 表示相机一直是家里的时间，外出时参照手机照片换成当地时间 |
| `analysis_paused` | `false` | 暂停看图 |
| `group_similar` | `true` | 连拍收成一叠、压缩过的小图归到原图下面 |
| `semantic_enabled` | 关 | 用一句话找图。刚开启、模型还在下载时 `features.semantic_search` 为 `preparing` |
| `vision_enabled` / `vision_base_url` / `vision_model` | 关 | 兼容 OpenAI 接口的视觉模型，地址写到 `/v1` 为止 |
| `vision_api_key` | | 只写不读，读取时只有 `vision_api_key_set`。换了服务地址会清空 |
| `vision_concurrency` / `vision_timeout` / `vision_extra_body` | 2 / 300 / `{}` | |
| `guess_places` | `false` | 用视觉模型推测没有 GPS 的照片在哪里拍的 |

`vision_remote: true` 表示模型不在本机或局域网。启用这样的模型时，没有同意过会返回 409 `upload_consent_required`；界面要先说明照片会发送到 `details.host`，用户同意后带上 `"vision_upload_consent": true` 重新提交。同意只对这个主机有效。

| 方法与路径 | 说明 |
| --- | --- |
| `POST /settings/vision/test` | 用已保存的设置连一次，返回服务上的模型名 |
| `GET /clock-rules`、`PUT /clock-rules` | 相机时钟校正规则，格式见 `server/pinejay/clock.py` |
| `GET /backups`、`POST /backups` | 用户数据的备份 |
| `GET /library` | 总数、首末日期、版本，以及 `features`：`semantic_search`（`ready` / `off` / `not_installed`）、`vision`（`ready` / `off`）、`auto_adjust` 和 `people`（`ready` / `off` / `not_installed`）、`place_names`、`metadata_reader`（`exiftool` / `basic`） |

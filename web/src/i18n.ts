const zh = {
  photos: "照片", map: "地图", albums: "相册", starred: "星标", settings: "设置", mainNav: "主导航",
  searchHint: "说说你要找的画面", searchLabel: "搜索照片", clear: "清除", filter: "筛选", camera: "相机", lens: "镜头", from: "从", to: "到", anyCamera: "全部相机", anyLens: "全部镜头", onlyRaw: "只看 RAW", reset: "全部清除",
  count: (n: number) => `${n.toLocaleString("zh-CN")} 张`, selected: (n: number) => `已选 ${n} 张`,
  star: "加星标", unstar: "取消星标", select: "选择", addToAlbum: "放进相册", removeFromAlbum: "移出相册", cancelSelect: "取消选择", newAlbum: "新建相册", albumName: "相册名称", create: "新建", rename: "改名", save: "保存", cancel: "取消", deleteAlbum: "删除相册",
  deleteAlbumAsk: (t: string) => `删除相册“${t}”？里面的照片不受影响。`, back: "返回", close: "关闭", previous: "上一张", next: "下一张", info: "照片信息", years: "跳到年份",
  guessedPlace: "推测的地点", guessedTime: "推测的时间", scene: "画面", modelSaid: "由模型描述，可能不准", noPlace: "不知道在哪里拍的", fixTime: "改时间", undoFix: "恢复原来的时间", file: "文件", offlinePhoto: "照片所在的文件夹没有连上，现在看到的是小图。", noPreview: "正在准备这张照片",
  emptyStar: "还没有星标照片", emptyStarHint: "看照片时按 S 或点星星，喜欢的就都在这里。", emptyAlbum: "这个相册还是空的", emptyAlbumHint: "在“照片”里选几张，点“放进相册”。", emptyAlbums: "还没有相册", emptyAlbumsHint: "把同一次旅行、同一个人的照片放到一起。",
  emptySearch: "没有找到", emptySearchHint: "换个说法，或者少写几个词试试。", emptyFilterHint: "放宽筛选条件试试。", emptyLibrary: "这里还没有照片", emptyLibraryHint: "选好照片文件夹后，照片会很快出现在这里。",
  byPicture: "按画面", byWords: "按文字", retry: "重试", broken: "这一页出错了", loadFailed: "没能取到照片", offline: "连不上 Pinejay，正在重试",
  working: "正在整理", working_scan: "正在找照片", working_identify: "正在认照片", working_meta: "正在读拍摄信息", working_preview: "正在准备小图", working_finish: "马上就好", working_vision: "正在看照片", working_embed: "正在看照片", working_geo: "正在判断地点", usable: "没整理完也能用",
  folders: "照片文件夹", foldersHint: "Pinejay 只读取这些文件夹，不会移动或改动里面的照片。", addFolder: "添加文件夹", removeFolder: "移除", removeFolderAsk: (n: string) => `不再显示“${n}”里的照片？文件不会被删除，重新添加后星标和相册会接回。`, scanNow: "现在检查新照片", chooseHere: "就用这个文件夹", up: "上一级", noSubfolders: "里面没有别的文件夹",
  st_online: "已连接", st_offline: "没有连上", st_pending: "还没有整理", st_suspicious: "少了很多照片", acceptMissing: "照片确实删了",
  welcome: "先告诉松鸦照片放在哪里", welcomeHint: "可以是电脑上的文件夹，也可以是移动硬盘。照片留在原处，不会上传，也不会被改动。",
  signIn: "登录", password: "密码", wrongPassword: "密码不对，再试一次", tooMany: (s: number) => `试错次数太多，请 ${Math.ceil(s)} 秒后再试`, signOut: "退出登录",
  lookAndFeel: "外观", theme_auto: "跟随系统", theme_light: "浅色", theme_dark: "深色",
  smart: "看懂照片", smartHint: "让模型看一遍照片，就能按画面内容来找。不开也能按时间、地点和相机找。", semantic: "用一句话找图", semanticHint: "模型在这台设备上运行，照片不会发出去。第一次开启要下载模型。", semanticMissing: "这个安装版本没有带上所需的组件。",
  here: "在这里拍的", mapEmpty: "还没有带地点的照片", mapHint: "手机拍的照片一般自带地点。", withoutPlace: (n: number) => `另有 ${n.toLocaleString("zh-CN")} 张不知道在哪里拍的`, guessedDot: "虚线圈是推测的地点", zoomIn: "放大", zoomOut: "缩小",
  day: (d: Date) => `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`, weekday: (d: Date) => "周" + "日一二三四五六"[d.getDay()], month: (y: string, m: string) => `${y}年${+m}月`, done: "完成", saved: "已保存", addedTo: (n: number, t: string) => `${n} 张已放进“${t}”`,
};
type Words = { [K in keyof typeof zh]: (typeof zh)[K] extends (...a: infer A) => string ? (...a: A) => string : string };
const en: Words = {
  photos: "Photos", map: "Map", albums: "Albums", starred: "Starred", settings: "Settings", mainNav: "Main",
  searchHint: "Describe the picture you want", searchLabel: "Search photos", clear: "Clear", filter: "Filter", camera: "Camera", lens: "Lens", from: "From", to: "To", anyCamera: "Any camera", anyLens: "Any lens", onlyRaw: "RAW only", reset: "Clear all",
  count: n => `${n.toLocaleString("en")} ${n === 1 ? "photo" : "photos"}`, selected: n => `${n} selected`,
  star: "Star", unstar: "Remove star", select: "Select", addToAlbum: "Add to album", removeFromAlbum: "Remove from album", cancelSelect: "Clear selection", newAlbum: "New album", albumName: "Album name", create: "Create", rename: "Rename", save: "Save", cancel: "Cancel", deleteAlbum: "Delete album",
  deleteAlbumAsk: t => `Delete the album “${t}”? The photos in it stay where they are.`, back: "Back", close: "Close", previous: "Previous", next: "Next", info: "Photo details", years: "Jump to year",
  guessedPlace: "Guessed place", guessedTime: "Guessed time", scene: "In the picture", modelSaid: "Described by a model, may be wrong", noPlace: "Place unknown", fixTime: "Change time", undoFix: "Restore original time", file: "File", offlinePhoto: "The folder holding this photo is not connected. You are seeing a small copy.", noPreview: "Getting this photo ready",
  emptyStar: "No starred photos yet", emptyStarHint: "Press S or the star while looking at a photo to keep it here.", emptyAlbum: "This album is empty", emptyAlbumHint: "Select some photos, then choose “Add to album”.", emptyAlbums: "No albums yet", emptyAlbumsHint: "Keep a trip or a person's photos together.",
  emptySearch: "Nothing found", emptySearchHint: "Try other words, or fewer of them.", emptyFilterHint: "Try loosening the filters.", emptyLibrary: "No photos here yet", emptyLibraryHint: "Once you choose a photo folder, pictures show up here quickly.",
  byPicture: "By picture", byWords: "By text", retry: "Try again", broken: "This page ran into a problem", loadFailed: "Could not load photos", offline: "Cannot reach Pinejay, trying again",
  working: "Organising", working_scan: "Looking for photos", working_identify: "Recognising files", working_meta: "Reading photo details", working_preview: "Preparing small copies", working_finish: "Almost done", working_vision: "Looking at photos", working_embed: "Looking at photos", working_geo: "Working out places", usable: "You can use it meanwhile",
  folders: "Photo folders", foldersHint: "Pinejay only reads these folders. It never moves or changes your photos.", addFolder: "Add folder", removeFolder: "Remove", removeFolderAsk: n => `Stop showing photos from “${n}”? No files are deleted, and stars and albums come back if you add it again.`, scanNow: "Check for new photos", chooseHere: "Use this folder", up: "Up", noSubfolders: "No folders inside",
  st_online: "Connected", st_offline: "Not connected", st_pending: "Not organised yet", st_suspicious: "Many photos missing", acceptMissing: "They were deleted",
  welcome: "Where do you keep your photos?", welcomeHint: "A folder on this computer or an external drive. Photos stay where they are: nothing is uploaded or changed.",
  signIn: "Sign in", password: "Password", wrongPassword: "Wrong password, try again", tooMany: s => `Too many attempts. Try again in ${Math.ceil(s)} seconds`, signOut: "Sign out",
  lookAndFeel: "Appearance", theme_auto: "Match system", theme_light: "Light", theme_dark: "Dark",
  smart: "Understanding photos", smartHint: "Let a model look through your photos so you can search by what is in them. Time, place and camera search work without it.", semantic: "Find photos with a sentence", semanticHint: "The model runs on this device and photos are not sent anywhere. Turning it on downloads the model once.", semanticMissing: "This installation does not include the required component.",
  here: "Taken here", mapEmpty: "No photos with a place yet", mapHint: "Photos from phones usually carry one.", withoutPlace: n => `${n.toLocaleString("en")} more with no known place`, guessedDot: "Dashed circles are guessed places", zoomIn: "Zoom in", zoomOut: "Zoom out",
  day: d => d.toLocaleDateString("en", { day: "numeric", month: "long", year: "numeric" }), weekday: d => d.toLocaleDateString("en", { weekday: "short" }), month: (y, m) => new Date(+y, +m - 1).toLocaleDateString("en", { month: "long", year: "numeric" }), done: "Done", saved: "Saved", addedTo: (n, t) => `${n} added to “${t}”`,
};
export const lang = navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en";
export const t: Words = lang === "zh" ? zh : en;
document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";

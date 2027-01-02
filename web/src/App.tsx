import { Album as AlbumIcon, Archive, ArchiveRestore, CalendarClock, ChevronDown, Clock, Download, Image as ImageIcon, Images, ListFilter, ListTodo, LogOut, Map as MapIcon, MapPin, Pencil, Play, RotateCcw, Search, Settings as Gear, Share2, SquarePen, Star, StarOff, Trash2, UserRoundX, UsersRound, X } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Progress } from "@/components/ui/progress";
import { Separator } from "@/components/ui/separator";
import { Toaster } from "@/components/ui/sonner";
import { Switch } from "@/components/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api, ApiError, signedOut } from "./api";
import { Ask, ChooseAlbum, NameAlbum } from "./Dialog";
import { Guard } from "./Guard";
import { t } from "./i18n";
import { clearFilters, countActiveFilters, filtersFromQuery, FOCAL_OPTIONS, ISO_OPTIONS, queryFromFilters, readFocalPreset, readIsoPreset, readShutterPreset, SHUTTER_OPTIONS, type FilterKey } from "./lib/filters";
import { go, setParams, useAlbums, useAsync, useLocation, useScan, useScrollRestore, useSource } from "./lib/hooks";
import { buildSearch, emptySearchSemanticNotice, exitSearchUrl, readScope, searchPlaceholder, searchUrl, withoutScopeUrl, withPlainUrl, type SearchScope, type SemanticState } from "./lib/search";
import { Permissions, useCan } from "./lib/permissions";
import { canOpenRawlab, rawlabLink } from "./lib/rawlab";
import { permissions } from "./types";
import { size } from "./lib/size";
import { downloadUrl } from "./lib/download";
import { enterFullscreen } from "./lib/slideshow";
import { OrderSwitch } from "./components/OrderSwitch";
import { BatchPlaceDialog, BatchTimeDialog } from "./components/BatchEdit";
import { Shortcuts, typing } from "./components/Shortcuts";
import { TitleEnd, TopEnd } from "./components/TitleEnd";
import { parseOrder, PhotoSource, TRIP_ORDERS } from "./lib/source";
import { readLook, readPalette, readTheme, resolveTheme, saveLook, savePalette, saveTheme, syncThemeColor, themeColor, yearHue, type Look, type Palette, type Theme } from "./lib/theme";
import { cn } from "./lib/utils";
import { LOOK_SPECS, LookContext } from "./looks";
import { clearUploads, UploadBar, UploadButton } from "./Uploads";
import type { Album, CorrectResult, Facets, Filters, Folder, FolderChildren, Photo, Scan, SessionRole, UnderstandPart, UnderstandResult, Zoom } from "./types";
import { span, Albums } from "./views/Albums";
import { FolderBreadcrumbs, FolderRoots, FolderSmallAction, folderUrl, photosViewUrl, SubfolderGrid, type PhotosView } from "./views/Folders";
import { MemoriesStrip } from "./views/Memories";
import { Overview } from "./views/Overview";
import { ShareAlbumDialog } from "./views/Sharing";
import { Wall } from "./Wall";

const loadViewer = () => import("./Viewer");
const Viewer = lazy(() => loadViewer().then(m => ({ default: m.Viewer })));
const Slideshow = lazy(() => import("./Slideshow").then(m => ({ default: m.Slideshow })));
const MapView = lazy(() => import("./views/MapView").then(m => ({ default: m.MapView })));
const Settings = lazy(() => import("./views/Settings").then(m => ({ default: m.Settings })));
const Welcome = lazy(() => import("./views/Settings").then(m => ({ default: m.Welcome })));
const SignIn = lazy(() => import("./views/Settings").then(m => ({ default: m.SignIn })));
const Copies = lazy(() => import("./views/Copies").then(m => ({ default: m.Copies })));
const Compare = lazy(() => import("./views/Compare").then(m => ({ default: m.Compare })));
const People = lazy(() => import("./views/People").then(m => ({ default: m.People })));
const PersonTitle = lazy(() => import("./views/People").then(m => ({ default: m.PersonTitle })));
const TogetherBar = lazy(() => import("./views/People").then(m => ({ default: m.TogetherBar })));
const dark = matchMedia("(prefers-color-scheme: dark)");
const roomy = matchMedia("(min-width: 1080px)");

function useTheme() {
  const [look, setLookState] = useState<Look>(readLook);
  const [theme, set] = useState<Theme>(readTheme);
  const [palette, setPal] = useState<Palette>(readPalette);
  const [system, setSystem] = useState(dark.matches);
  useEffect(() => { const on = () => setSystem(dark.matches); dark.addEventListener("change", on); return () => dark.removeEventListener("change", on); }, []);
  const now = resolveTheme(theme, system);
  document.documentElement.dataset.look = look;
  document.documentElement.dataset.theme = now;
  document.documentElement.dataset.palette = palette;
  useEffect(() => { syncThemeColor(themeColor(look, now)); }, [look, now]);
  return {
    look, theme, now, palette,
    setLook: (v: Look) => { saveLook(v); setLookState(v); },
    setTheme: (v: Theme) => { saveTheme(v); set(v); },
    setPalette: (v: Palette) => { savePalette(v); setPal(v); },
  };
}

export function App() {
  const { data: session, reload } = useAsync(api.session, []);
  const theme = useTheme();
  useEffect(() => { signedOut.addEventListener("change", reload); return () => signedOut.removeEventListener("change", reload); }, [reload]);
  useEffect(() => { if (session && !session.authenticated) clearUploads(); }, [session]);
  useEffect(() => {
    if (session?.role !== "family") return;
    const check = () => { if (!document.hidden) reload(); };
    const timer = setInterval(check, 10000);
    addEventListener("focus", check);
    return () => { clearInterval(timer); removeEventListener("focus", check); };
  }, [session?.role, reload]);
  if (!session) return null;
  const rights = session.can ?? (session.role === "family" ? [] : permissions);
  const content = !session.authenticated
    ? (session.mode === "password" ? <Suspense><SignIn onDone={reload} /></Suspense> : <div className="welcome outline-none" tabIndex={-1}><img src="/icon-256.png" width={96} height={96} alt="" /><h1>RawLab Photos</h1><p>{t.offline}</p></div>)
    : <Permissions.Provider value={rights}><Main key={[session.role, ...rights].join()} mode={session.mode} role={session.role ?? "owner"} {...theme} /></Permissions.Provider>;
  return <LookContext.Provider value={theme.look}>{content}<Toaster theme={theme.now} position="bottom-center" /></LookContext.Provider>;
}

const NAV = [["/", "photos", Images], ["/map", "map", MapIcon], ["/people", "people", UsersRound], ["/albums", "albums", AlbumIcon], ["/starred", "starred", Star]] as const;

function Main({ mode, role, look, setLook, theme, now, palette, setTheme, setPalette }: { mode: string; role: SessionRole } & ReturnType<typeof useTheme>) {
  const can = useCan();
  const readonly = role === "family";
  const spec = LOOK_SPECS[look];
  const loc = useLocation();
  const { path, query: q } = loc;
  useScrollRestore(loc);
  const { scan, lost, poke } = useScan(!readonly);
  useEffect(() => { folderCache.clear(); }, [role]);
  useEffect(() => {
    if (sessionStorage.getItem("pinejay_restored")) {
      sessionStorage.removeItem("pinejay_restored");
      toast(t.backupRestoreDone);
    }
  }, []);
  useEffect(() => { if (readonly && (path === "/settings" || path === "/copies" || path === "/compare")) go("/", true); }, [readonly, path]);
  const { data: library, reload: reloadLibrary } = useAsync(api.library, []);
  const { data: folders, reload: reloadFolders } = useAsync(api.folders, []);
  const { albums, error: albumsError, reload: reloadAlbums, put: putAlbum } = useAlbums();
  const [todoOverride, setTodoOverride] = useState<number | null | undefined>(undefined);
  useEffect(() => { if (library) setTodoOverride(library.todo_album_id); }, [library]);
  const todoAlbumId = todoOverride !== undefined ? todoOverride : (library?.todo_album_id ?? null);
  const onTodoAlbumChange = useCallback((id: number | null) => { setTodoOverride(id); reloadLibrary(); }, [reloadLibrary]);
  const [tuckRev, setTuckRev] = useState(0);
  const changed = useCallback(() => { reloadFolders(); reloadLibrary(); setTuckRev(n => n + 1); void poke(); }, [reloadFolders, reloadLibrary, poke]);
  // 首页空闲后提前取好大图模块，第一次点开照片不额外等待
  useEffect(() => {
    const idle = window.requestIdleCallback ?? ((fn: () => void) => window.setTimeout(fn, 1200));
    const cancel = window.cancelIdleCallback ?? clearTimeout;
    const handle = idle(() => { void loadViewer(); });
    return () => cancel(handle);
  }, []);

  const albumId = Number(/^\/albums\/(\d+)$/.exec(path)?.[1] ?? 0);
  const personId = Number(/^\/people\/(\d+)$/.exec(path)?.[1] ?? 0);
  const similarId = Number(/^\/similar\/(\d+)$/.exec(path)?.[1] ?? 0);
  const text = path === "/search" ? q.get("q") ?? "" : "";
  const openRawlab = library?.rawlab_connected && !readonly && mode === "password" && !window.pinejayDesktop && canOpenRawlab(navigator)
    ? (ids: number[]) => {
      const url = rawlabLink(library.library_id, ids);
      if (!url) { toast(t.rawlabLimit); return; }
      const link = document.createElement("a");
      link.href = url;
      link.click();
      setTimeout(() => { if (!document.hidden && document.hasFocus()) toast(t.rawlabHelp); }, 2000);
    } : undefined;
  const semanticState = library?.features.semantic_search;
  const smart = semanticState === "ready";
  const rawScope = readScope(path, q);
  // 只有一个照片文件夹且在根目录时就是全库，不再多显示一层文件夹范围
  const scope = folders?.length === 1 && rawScope?.kind === "folder" && !rawScope.dir ? null : rawScope;
  const scopeName = useScopeName(scope, albums, folders);
  const singleFolder = folders?.length === 1;
  const photo = Number(q.get("photo") ?? 0);
  const play = q.get("play") === "1";
  const open = path === "/" ? "photos" : path.startsWith("/albums") || path === "/trip" || path === "/archive" ? "albums" : path.startsWith("/people") ? "people" : (path === "/copies" || path === "/compare") ? "settings" : path.slice(1);
  const area = q.get("area");
  const isFolderView = path === "/" && q.get("view") === "folders";
  const wall = path === "/" || path === "/trip" || path === "/starred" || path === "/archive" || similarId > 0 || albumId > 0 || personId > 0 || path === "/search" && !!text;
  const [activeYear, setActiveYear] = useState<string | null>(null);
  const [hasRail, setHasRail] = useState(false);
  const [topEnd, setTopEnd] = useState<HTMLElement | null>(null), [wide, setWide] = useState(roomy.matches);
  useEffect(() => { const on = () => setWide(roomy.matches); roomy.addEventListener("change", on); return () => roomy.removeEventListener("change", on); }, []);
  useEffect(() => { if (!wall || isFolderView) { setActiveYear(null); setHasRail(false); } }, [wall, isFolderView, path]);
  // 要放在所有钩子之后：文件夹列表读到之前会先完整画一次，提前返回会让整页报错变空白
  if (folders && !folders.length && path !== "/settings") {
    if (readonly) return <div className="welcome outline-none" tabIndex={-1}><img src="/icon-256.png" width={96} height={96} alt="" /><h1>{t.emptyLibrary}</h1><Button variant="secondary" className="mt-2" onClick={() => void api.signOut().finally(() => location.assign("/"))}>{t.signOut}</Button></div>;
    return <Suspense><Welcome onDone={() => { changed(); go("/"); }} /></Suspense>;
  }
  const showBoard = spec.hasBoard && hasRail;
  const activeHue = wall && !isFolderView && spec.syncYearHue ? yearHue(activeYear) : null;
  return <TopEnd.Provider value={wide ? topEnd : null}><div className={showBoard ? "app with-rail" : "app"} data-hue={activeHue ?? undefined}>
    <button type="button" className="skip" onClick={() => document.querySelector<HTMLElement>("main .scroll .open, main .scroll button, main .scroll a")?.focus()}>{t.skipToContent}</button>
    <nav className="side" aria-label={t.mainNav}>
      <a className="brand" href="/" onClick={e => { e.preventDefault(); go("/"); }}>
        <img src="/icon-64.png" width={32} height={32} alt="" />
        <span className="brand-text"><b>RawLab <span>Photos</span></b></span>
      </a>
      {NAV.map(([href, name, Icon]) => <a key={href} href={href} aria-current={open === name ? "page" : undefined} onClick={e => { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go(href); }}><Icon size={19} strokeWidth={1.8} /><span>{t[name]}</span></a>)}
      <span className="grow" />
      {!readonly && <Status scan={scan} lost={lost} />}
      {readonly
        ? <button type="button" onClick={() => void api.signOut().finally(() => location.assign("/"))}><LogOut size={19} strokeWidth={1.8} /><span>{t.signOut}</span></button>
        : <a href="/settings" aria-current={open === "settings" ? "page" : undefined} onClick={e => { e.preventDefault(); go("/settings"); }}><Gear size={19} strokeWidth={1.8} /><span>{t.settings}</span></a>}
    </nav>
    <main tabIndex={-1} className="outline-none">
      <TopBar key={text} text={text} filterable={wall} scopeName={scopeName} semanticState={semanticState} tuckRev={tuckRev} libraryTucked={library?.tucked} endRef={setTopEnd} />
      <Guard key={path}><Suspense>{path === "/map" ? <MapView theme={now} relief={readonly ? undefined : (scan ? scan.relief.top : lost === null ? undefined : 0)} reliefState={readonly ? null : (scan?.relief ?? null)} readonly={readonly} onReliefChange={changed} area={area} setArea={a => setParams({ area: a, photo: null })}>{area && <PhotoLibrary key={`${area}:${look}`} filters={{ bbox: area }} byMonth={spec.mapByMonth} flat={false} compact hideYears sort={spec.mapByMonth ? undefined : "newest"} {...{ photo, albums, albumsError, reloadAlbums, putAlbum, openRawlab, todoAlbumId, onTodoAlbumChange, onTuckChange: changed, scan, smart, singleFolder, readonly }} title={<h1>{t.here}</h1>} empty={["", ""]} />}</MapView>
        : !readonly && path === "/settings" ? <div className="scroll" data-scroll><Settings {...{ look, setLook, theme, setTheme, palette, setPalette, mode, library, changed, scan }} /></div>
        : !readonly && path === "/copies" ? <div className="scroll" data-scroll><Copies /></div>
        : !readonly && path === "/compare" ? <div className="scroll" data-scroll><Compare /></div>
        : path === "/people" ? <div className="scroll" data-scroll><People {...{ library, scan, readonly, changed }} /></div>
        : path === "/albums" ? <div className="scroll" data-scroll><AlbumsPage albums={albums} archived={library?.tucked} todoAlbumId={todoAlbumId} readonly={readonly} error={albumsError} reload={reloadAlbums} put={putAlbum} /></div>
        : <div className="scroll" data-scroll><PhotoPage key={path} {...{ path, q, albumId, personId, similarId, text, smart, semanticState, singleFolder, readonly, scope, scopeName, photo, play, folders, albums, albumsError, reloadAlbums, putAlbum, openRawlab, todoAlbumId, onTodoAlbumChange, onTuckChange: changed, scan, uploadRev: readonly ? tuckRev : undefined, canUpload: can("upload") && !!library?.inbox_folder_id, onYearChange: setActiveYear, onRailChange: setHasRail }} /></div>}</Suspense></Guard>
      <UploadBar onScan={changed} />
      <Shortcuts />
    </main>
    {showBoard && <div className="rail-board" aria-hidden="true" />}
  </div></TopEnd.Provider>;
}

function useScopeName(scope: SearchScope | null, albums: Album[] | undefined, folders: Folder[] | undefined): string | null {
  const personId = scope?.kind === "person" ? scope.id : 0;
  const needTrips = scope?.kind === "trip";
  const { data: person } = useAsync(() => personId ? api.person(personId) : Promise.resolve(null), [personId]);
  const { data: trips } = useAsync(() => needTrips ? api.trips() : Promise.resolve(null), [needTrips]);
  if (!scope) return null;
  if (scope.kind === "starred") return t.starred;
  if (scope.kind === "album") return albums?.find(a => a.id === scope.id)?.title ?? null;
  if (scope.kind === "person") return person ? (person.name ?? t.whoIsThis) : null;
  if (scope.kind === "folder") return scope.dir ? (scope.dir.split("/").at(-1) ?? scope.dir) : (folders?.find(f => f.id === scope.id)?.name ?? null);
  return trips?.find(x => x.from === scope.from && x.to === scope.to)?.title ?? t.trip;
}

function Status({ scan, lost }: { scan: Scan | null; lost: boolean | null }) {
  if (lost) return <p className="status" role="status">{t.offline}</p>;
  if (!scan) return null;
  if (scan.disk_low) return <div className="status" role="status"><b>{t.diskLowTitle}</b><span>{t.diskLowHint}</span></div>;
  const stage = scan.running ? scan.stage : scan.video?.running ? scan.video.stage : scan.insight.running ? scan.insight.stage : scan.relief.download ? "relief" : null;
  if (!stage) return null;
  const got = stage === "embed" ? scan.insight.semantic_download : stage === "relief" ? scan.relief.download : null;
  const label = t[`working_${got && stage === "embed" ? "download" : stage}` as "working"] ?? t.working, p = got ?? scan.progress[stage as "meta"] as { done?: number; total?: number } | undefined, say = (n: number) => got ? size(n) : n.toLocaleString();
  const pct = p?.total ? Math.min(100, Math.round(((p.done ?? 0) / p.total) * 100)) : 0;
  return <div className="status" role="status"><b>{label}</b>{!!p?.total && <><Progress value={pct} aria-label={label} className="my-1 h-1" /><span className="num">{say(p.done ?? 0)} / {say(p.total)}</span></>}<span>{t.usable}</span></div>;
}

function TopBar({ text, filterable, scopeName, semanticState, tuckRev, libraryTucked, endRef }: { text: string; filterable: boolean; scopeName: string | null; semanticState?: SemanticState; tuckRev: number; libraryTucked?: number; endRef(el: HTMLElement | null): void }) {
  const [value, set] = useState(text), input = useRef<HTMLInputElement>(null);
  const { path, query: q } = useLocation();
  const n = countActiveFilters(q, path === "/trip");
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "/" && !(e.target as HTMLElement).closest('input,textarea,select,dialog,[role="dialog"],[role="alertdialog"],[role="combobox"],[role="listbox"],[role="menu"],[contenteditable]')) {
        e.preventDefault(); input.current?.focus();
      }
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, []);
  return <div className="top">
    <form className="search" role="search" onSubmit={e => { e.preventDefault(); go(searchUrl(value, path, q)); input.current?.blur(); }}>
      <Search size={19} aria-hidden="true" /><input ref={input} type="search" enterKeyHint="search" aria-label={t.searchLabel} placeholder={searchPlaceholder(scopeName, semanticState, t)} value={value} onChange={e => set(e.target.value)} />
      {value && <Button type="button" variant="ghost" size="icon-sm" className="size-[30px] rounded-full text-muted-foreground hover:bg-well hover:text-foreground" aria-label={t.clear} title={t.clear} onClick={() => { set(""); if (text) go(exitSearchUrl(path, q)); else input.current?.focus(); }}><X className="size-[17px]" /></Button>}
    </form>
    {filterable && <Popover>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" className={cn("filter-trigger relative size-10 rounded-full max-[760px]:size-11", n > 0 && "active")} aria-label={n ? `${t.filter} ${n}` : t.filter} title={t.filter}>
          <ListFilter className="size-5" />
          {n > 0 && <Badge className="filter-badge absolute right-0.5 top-0.5 h-4 min-w-4 px-1 text-xs leading-none digits">{n}</Badge>}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" collisionPadding={{ top: 10, right: 10, bottom: 72, left: 10 }} className="filter-popover w-[320px] max-w-[calc(100vw-20px)] max-h-[min(calc(100dvh-136px),var(--radix-popover-content-available-height,calc(100dvh-136px)))] flex flex-col p-0 overflow-hidden">
        <FilterPanel q={q} n={n} tuckRev={tuckRev} libraryTucked={libraryTucked} inArchive={path === "/archive"} inTrip={path === "/trip"} />
      </PopoverContent>
    </Popover>}
    <div ref={endRef} className="top-end" />
  </div>;
}

function FilterPanel({ q, n, tuckRev, libraryTucked, inArchive, inTrip }: { q: URLSearchParams; n: number; tuckRev: number; libraryTucked?: number; inArchive: boolean; inTrip: boolean }) {
  const { data } = useAsync<Facets>(api.facets, [tuckRev]);
  const pick = (key: string, id: string, any: string, list?: { value: string | number; count: number }[]) => (
    <NativeSelect id={id} className="w-full" value={q.get(key) ?? ""} onChange={e => setParams({ [key]: e.target.value }, true)}>
      <NativeSelectOption value="">{any}</NativeSelectOption>
      {q.get(key) && !list && <NativeSelectOption value={q.get(key)!}>{q.get(key)}</NativeSelectOption>}
      {list?.map(o => <NativeSelectOption key={o.value} value={String(o.value)}>{o.value}（{o.count.toLocaleString()}）</NativeSelectOption>)}
    </NativeSelect>
  );
  const media = q.get("media") ?? "";
  const tucked = q.get("tucked") ?? "";
  const tuckedCount = data?.tucked ?? libraryTucked ?? 0;
  const iso = readIsoPreset(q.get("iso"));
  const focal = readFocalPreset(q.get("focal"));
  const shutter = readShutterPreset(q.get("shutter"));
  return <div className="flex min-h-0 flex-1 flex-col" role="group" aria-label={t.filter}>
    <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-[18px] grid gap-3.5">
      <div className="grid gap-1.5">
        <Label className="text-muted-foreground font-normal">{t.mediaType}</Label>
        <ToggleGroup type="single" variant="segmented" value={media || "all"} onValueChange={v => { if (v) setParams({ media: v === "all" ? null : v }, true); }} aria-label={t.mediaType} className="w-full">
          <ToggleGroupItem value="all" className="flex-1">{t.mediaAll}</ToggleGroupItem>
          <ToggleGroupItem value="photo" className="flex-1">{t.mediaPhoto}</ToggleGroupItem>
          <ToggleGroupItem value="video" className="flex-1">{t.mediaVideo}</ToggleGroupItem>
        </ToggleGroup>
      </div>
      {!inArchive && (tuckedCount > 0 || tucked) && <div className="grid gap-1.5">
        <div className="flex items-baseline justify-between gap-2">
          <Label className="text-muted-foreground font-normal">{t.tuckedFilter}</Label>
          {tuckedCount > 0 && <span className="soft num text-xs">{t.tuckedCount(tuckedCount)}</span>}
        </div>
        <ToggleGroup type="single" variant="segmented" value={tucked || "hide"} onValueChange={v => { if (v) setParams({ tucked: v === "hide" ? null : v }, true); }} aria-label={t.tuckedFilter} className="w-full">
          <ToggleGroupItem value="hide" className="flex-auto px-2">{t.tuckedHide}</ToggleGroupItem>
          <ToggleGroupItem value="only" className="flex-auto px-2">{t.tuckedOnly}</ToggleGroupItem>
          <ToggleGroupItem value="all" className="flex-auto px-2">{t.tuckedAll}</ToggleGroupItem>
        </ToggleGroup>
      </div>}
      <div className="grid gap-1.5"><Label htmlFor="filter-camera" className="text-muted-foreground font-normal">{t.camera}</Label>{pick("camera", "filter-camera", t.anyCamera, data?.cameras)}</div>
      <div className="grid gap-1.5"><Label htmlFor="filter-lens" className="text-muted-foreground font-normal">{t.lens}</Label>{pick("lens", "filter-lens", t.anyLens, data?.lenses)}</div>
      <Separator />
      <div className="grid gap-3" role="group" aria-labelledby="filter-shot-heading">
        <p id="filter-shot-heading" className="text-xs font-medium text-muted-foreground">{t.shotParams}</p>
        <div className="grid gap-1.5">
          <Label htmlFor="filter-iso" className="text-muted-foreground font-normal">{t.iso}</Label>
          <NativeSelect id="filter-iso" className="w-full" value={iso} onChange={e => setParams({ iso: e.target.value || null }, true)}>
            <NativeSelectOption value="">{t.paramAny}</NativeSelectOption>
            {ISO_OPTIONS.map(v => <NativeSelectOption key={v} value={v}>{t[`iso_${v}`]}</NativeSelectOption>)}
          </NativeSelect>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="filter-focal" className="text-muted-foreground font-normal">{t.focal}</Label>
          <NativeSelect id="filter-focal" className="w-full" value={focal} onChange={e => setParams({ focal: e.target.value || null }, true)}>
            <NativeSelectOption value="">{t.paramAny}</NativeSelectOption>
            {FOCAL_OPTIONS.map(v => <NativeSelectOption key={v} value={v}>{t[`focal_${v}`]}</NativeSelectOption>)}
          </NativeSelect>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="filter-shutter" className="text-muted-foreground font-normal">{t.shutter}</Label>
          <NativeSelect id="filter-shutter" className="w-full" value={shutter} onChange={e => setParams({ shutter: e.target.value || null }, true)}>
            <NativeSelectOption value="">{t.paramAny}</NativeSelectOption>
            {SHUTTER_OPTIONS.map(v => <NativeSelectOption key={v} value={v}>{t[`shutter_${v}`]}</NativeSelectOption>)}
          </NativeSelect>
        </div>
      </div>
      <Separator />
      {!inTrip && <div className="grid grid-cols-2 gap-2.5">
        <div className="grid gap-1.5"><Label htmlFor="filter-from" className="text-muted-foreground font-normal">{t.from}</Label><Input id="filter-from" type="date" value={q.get("from") ?? ""} max={q.get("to") ?? undefined} onChange={e => setParams({ from: e.target.value }, true)} /></div>
        <div className="grid gap-1.5"><Label htmlFor="filter-to" className="text-muted-foreground font-normal">{t.to}</Label><Input id="filter-to" type="date" value={q.get("to") ?? ""} min={q.get("from") ?? undefined} onChange={e => setParams({ to: e.target.value }, true)} /></div>
      </div>}
      <div className="grid gap-1">
        <label htmlFor="filter-raw" className="flex min-h-9 items-center justify-between gap-2.5 py-1 text-sm cursor-pointer">
          <span>{t.onlyWithRaw}</span>
          <Switch id="filter-raw" checked={q.get("raw") === "1"} onCheckedChange={v => setParams({ raw: v ? "1" : null }, true)} />
        </label>
        <label htmlFor="filter-edited" className="flex min-h-9 items-center justify-between gap-2.5 py-1 text-sm cursor-pointer">
          <span>{t.onlyEdited}</span>
          <Switch id="filter-edited" checked={q.get("edited") === "1"} onCheckedChange={v => setParams({ edited: v ? "1" : null }, true)} />
        </label>
      </div>
    </div>
    {n > 0 && <div className="shrink-0 border-t border-border bg-popover px-[18px] py-3">
      <Button variant="secondary" className="w-full" onClick={() => setParams(clearFilters(inTrip), true)}>{t.reset}</Button>
    </div>}
  </div>;
}

function activeFilterItems(q: URLSearchParams, skipDates = false): { key: FilterKey; label: string }[] {
  const out: { key: FilterKey; label: string }[] = [];
  const media = q.get("media");
  if (media === "photo") out.push({ key: "media", label: t.mediaPhoto });
  else if (media === "video") out.push({ key: "media", label: t.mediaVideo });
  const tucked = q.get("tucked");
  if (tucked === "only") out.push({ key: "tucked", label: `${t.tuckedFilter}：${t.tuckedOnly}` });
  else if (tucked === "all") out.push({ key: "tucked", label: `${t.tuckedFilter}：${t.tuckedAll}` });
  const camera = q.get("camera");
  if (camera) out.push({ key: "camera", label: t.tagCamera(camera) });
  const lens = q.get("lens");
  if (lens) out.push({ key: "lens", label: `${t.lens}：${lens}` });
  const iso = readIsoPreset(q.get("iso"));
  if (iso) out.push({ key: "iso", label: t.chipIso(t[`iso_${iso}`]) });
  const focal = readFocalPreset(q.get("focal"));
  if (focal) out.push({ key: "focal", label: t.chipFocal(t[`focal_${focal}`]) });
  const shutter = readShutterPreset(q.get("shutter"));
  if (shutter) out.push({ key: "shutter", label: t.chipShutter(t[`shutter_${shutter}`]) });
  if (q.get("raw") === "1") out.push({ key: "raw", label: t.onlyWithRaw });
  if (!skipDates) {
    const from = q.get("from");
    if (from) out.push({ key: "from", label: t.chipFrom(from) });
    const to = q.get("to");
    if (to) out.push({ key: "to", label: t.chipTo(to) });
  }
  if (q.get("edited") === "1") out.push({ key: "edited", label: t.onlyEdited });
  return out;
}

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

function autoAlbumLabels(filters: Filters): string[] {
  const from = typeof filters.date_from === "string" ? filters.date_from : "";
  const to = typeof filters.date_to === "string" ? filters.date_to : "";
  const hasRange = ISO_DATE.test(from) && ISO_DATE.test(to);
  const out = activeFilterItems(queryFromFilters(filters), hasRange).map(item => item.label);
  if (hasRange) out.push(from === to ? t.day(new Date(`${from}T00:00:00`)) : span({ from, to }));
  if (typeof filters.year === "number") out.push(t.tagYear(String(filters.year)));
  if (typeof filters.place === "string" && filters.place) out.push(t.tagPlace(filters.place));
  return out;
}

function FilterChipButtons({ items }: { items: { key: FilterKey; label: string }[] }) {
  return <>{items.map(item => (
    <Button key={item.key} type="button" variant="secondary" size="sm" className="h-7 rounded-full px-3 text-[13px] font-normal" aria-label={t.removeFilter(item.label)} title={t.removeFilter(item.label)} onClick={() => setParams({ [item.key]: null }, true)}>
      <span>{item.label}</span><X className="size-3.5 text-muted-foreground" aria-hidden="true" />
    </Button>
  ))}</>;
}

function FilterChips({ q, skipDates = false, readonlyLabels }: { q: URLSearchParams; skipDates?: boolean; readonlyLabels?: string[] }) {
  const items = activeFilterItems(q, skipDates);
  const saved = readonlyLabels ?? [];
  if (!items.length && !saved.length) return null;
  return <div className="search-chips" role="group" aria-label={t.filter}>
    {saved.map(label => <Badge key={label} variant="secondary" className="h-7 rounded-full px-3 text-[13px] font-normal text-muted-foreground">{label}</Badge>)}
    <FilterChipButtons items={items} />
  </div>;
}

interface Shared { openRawlab?(ids: number[]): void; uploadRev?: number; photo: number; play?: boolean; albums: Album[] | undefined; albumsError?: unknown; reloadAlbums(): void; putAlbum(a: Album): void; todoAlbumId: number | null; onTodoAlbumChange(id: number | null): void; onTuckChange?(): void; scan: Scan | null; smart: boolean; semanticState?: SemanticState; singleFolder?: boolean; readonly?: boolean; onYearChange?(year: string | null): void; onRailChange?(hasRail: boolean): void }
function PhotoPage({ path, q, albumId, personId, similarId, text, scope, scopeName, folders, canUpload, ...shared }: Shared & { canUpload: boolean; path: string; q: URLSearchParams; albumId: number; personId: number; similarId: number; text: string; scope: SearchScope | null; scopeName: string | null; folders: Folder[] | undefined }) {
  const can = useCan();
  const narrowed = filtersFromQuery(q);
  const any = Object.values(narrowed).some(Boolean), album = shared.albums?.find(a => a.id === albumId);
  const filterChips = any ? <FilterChips q={q} /> : null;
  const [merged, again] = useState(0); // 合并后照片变多了，重新取一遍
  const [memPhotos, setMemPhotos] = useState<Photo[] | null>(null);
  const memSource = useMemo(() => memPhotos ? PhotoSource.fromList(memPhotos) : null, [memPhotos]);
  const onMemLoaded = useCallback((list: Photo[]) => setMemPhotos(prev => {
    if (prev && prev.length === list.length && prev.every((p, i) => p.id === list[i]?.id)) return prev;
    return list;
  }), []);
  const openMemory = useCallback((id: number, list: Photo[]) => {
    setMemPhotos(list);
    setParams({ photo: String(id), mem: "1" });
  }, []);
  const by = q.get("by") === "year" ? "year" : q.get("by") === "month" ? "month" : undefined;
  const zoom = <ViewSwitch value={by ?? "day"} onChange={v => setParams({ by: v === "day" ? null : v, photo: null })} />;
  if (path === "/starred") return <PhotoLibrary {...shared} byMonth by={by} filters={{ ...narrowed, starred: true }} title={<h1>{t.starred}</h1>} titleEnd={zoom} hideTitleEndWhenEmpty belowTitle={filterChips} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.emptyStar, can("star") ? t.emptyStarHint : ""]} leaveOnUnstar={can("star")} />;
  if (path === "/archive") return <PhotoLibrary {...shared} byMonth by={by} filters={{ ...narrowed, tucked: "only" }} title={<h1>{t.archive}</h1>} titleEnd={zoom} hideTitleEndWhenEmpty belowTitle={<>
    <p className="folder-note text-muted-foreground">{t.archiveHint}{!shared.readonly && t.archiveUndoHint}</p>
    {filterChips}
  </>} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.emptyArchive, shared.readonly ? "" : t.emptyArchiveHint]} />;
  const keep = (title: string, more: Filters = {}) => !can("albums") ? null : <KeepAlbum title={title} filters={Object.fromEntries(Object.entries({ ...narrowed, ...more }).filter(([, v]) => v !== undefined))} reload={shared.reloadAlbums} put={shared.putAlbum} />;
  if (path === "/trip") return <TripPage {...shared} q={q} filters={narrowed} keep={keep} belowTitle={<FilterChips q={q} skipDates />} />;
  if (similarId > 0) return <SimilarPage {...shared} to={similarId} filters={narrowed} belowTitle={filterChips} />;
  if (albumId) {
    // 刷新直达相册页时，等相册列表回来再按普通/自动相册对应的默认顺序加载，避免先画错再跳
    if (shared.albums === undefined) {
      if (shared.albumsError) return <div className="library"><div className="empty"><h2>{t.loadFailed}</h2><Button variant="secondary" onClick={shared.reloadAlbums}>{t.retry}</Button></div></div>;
      return <div className="library" />;
    }
    const isAuto = !!album?.filters;
    const order = isAuto ? parseOrder(q.get("order"), AUTO_ALBUM_ORDERS, "newest") : parseOrder(q.get("order"), MANUAL_ALBUM_ORDERS, "album");
    const showOrder = !!album && (album.photos > 0 || any);
    const orderControl = showOrder ? <OrderSwitch value={order} options={isAuto ? AUTO_ALBUM_ORDERS : MANUAL_ALBUM_ORDERS} onChange={v => setParams({ order: v, photo: null }, true)} /> : null;
    const savedLabels = album?.filters ? autoAlbumLabels(album.filters) : undefined;
    const albumBelow = (album?.description || savedLabels?.length || any) ? <>
      {album?.description && <p className="soft px-4 pb-3 whitespace-pre-wrap break-words">{album.description}</p>}
      <FilterChips q={q} readonlyLabels={savedLabels} />
    </> : null;
    return <PhotoLibrary {...shared} byMonth={order !== "album"} sort={order} filters={{ ...narrowed, album_id: albumId }} album={isAuto ? undefined : album} belowTitle={albumBelow} title={album ? <AlbumTitle album={album} todoAlbumId={shared.todoAlbumId} onTodoAlbumChange={shared.onTodoAlbumChange} readonly={shared.readonly} reload={shared.reloadAlbums} put={shared.putAlbum} /> : null} titleEnd={orderControl} hideTitleEndWhenEmpty={!any} hidePlay={!album || (!any && album.photos === 0)} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.emptyAlbum, shared.readonly ? "" : t.emptyAlbumHint]} />;
  }
  if (personId) {
    const withIds = [...new Set(q.getAll("with").map(Number).filter(n => Number.isSafeInteger(n) && n > 0 && n !== personId))];
    const allPersonIds = [personId, ...withIds];
    const setWithIds = (nextIds: number[]) => {
      const next = new URLSearchParams(q);
      next.delete("with");
      next.delete("photo");
      for (const id of nextIds) next.append("with", String(id));
      const qs = next.toString();
      go(qs ? `/people/${personId}?${qs}` : `/people/${personId}`);
    };
    const personFilter = allPersonIds.length === 1 ? personId : allPersonIds;
    const below = <>{filterChips}<Suspense><TogetherBar personId={personId} withIds={withIds} refreshKey={merged}
      onAdd={id => setWithIds([...withIds, id])}
      onRemove={id => setWithIds(withIds.filter(x => x !== id))}
      keep={withIds.length > 0 ? title => keep(title, { person_id: personFilter }) : undefined} /></Suspense></>;
    return <PhotoLibrary key={`${merged}:${withIds.join(",")}`} {...shared} byMonth by={by} titleEnd={zoom} hideTitleEndWhenEmpty filters={{ ...narrowed, person_id: personFilter }} person={withIds.length ? undefined : personId} title={<PersonTitle id={personId} readonly={shared.readonly} onMerged={() => again(n => n + 1)} />} belowTitle={below} empty={any || withIds.length ? [t.emptySearch, t.emptyFilterHint] : [t.noPreview, ""]} />;
  }
  if (path === "/search") return <SearchPage {...shared} q={q} text={text} scope={scope} scopeName={scopeName} narrowed={narrowed} any={any} by={by} zoom={zoom} />;
  const viewMode = q.get("view") === "folders" ? "folders" : by ?? "day";
  const viewSwitch = <>{canUpload && <UploadButton />}<ViewSwitch folders value={viewMode} onChange={v => go(photosViewUrl(v, q))} /></>;
  if (viewMode === "folders") return <FolderPage {...shared} q={q} folders={folders} narrowed={narrowed} any={any} viewSwitch={viewSwitch} keep={keep} />;
  const showMemories = !any && !by;
  const memStrip = showMemories ? <MemoriesStrip scan={shared.scan} readonly={shared.readonly} onLoaded={onMemLoaded} onOpen={openMemory} /> : null;
  const viewerSource = showMemories && q.get("mem") === "1" ? memSource : null;
  return <PhotoLibrary {...shared} byMonth by={by} filters={narrowed} title={any ? <><h1>{t.filtered}</h1>{keep("")}</> : <h1>{t.photos}</h1>} titleEnd={viewSwitch} belowTitle={any ? filterChips : memStrip} viewerSource={viewerSource} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.emptyLibrary, t.emptyLibraryHint]} />;
}

function ViewSwitch({ value, folders, onChange }: { value: PhotosView; folders?: boolean; onChange(v: PhotosView): void }) {
  const names = { year: t.viewYear, month: t.viewMonth, day: t.viewDay, ...(folders && { folders: t.viewFolders }) };
  return <ToggleGroup type="single" variant="segmented" value={value} onValueChange={v => { if (v) onChange(v as PhotosView); }} aria-label={t.viewMode} className="max-w-full">
    {Object.entries(names).map(([v, name]) => <ToggleGroupItem key={v} value={v} className="px-2.5 sm:px-3.5">{name}</ToggleGroupItem>)}
  </ToggleGroup>;
}

/** 缓存最近访问过的文件夹层级数据，后退时能首帧直接画出已展开的子文件夹卡片并准确恢复滚动位置。 */
const folderCache = new Map<string, FolderChildren>();
function putFolderCache(key: string, data: FolderChildren) {
  folderCache.delete(key);
  folderCache.set(key, data);
  if (folderCache.size > 24) folderCache.delete(folderCache.keys().next().value!);
}

function FolderPage({ q, folders, narrowed, any, viewSwitch, keep, ...shared }: Shared & { q: URLSearchParams; folders: Folder[] | undefined; narrowed: Filters; any: boolean; viewSwitch: React.ReactNode; keep(title: string, more?: Filters): React.ReactNode }) {
  const folderParam = Number(q.get("folder") ?? 0);
  const dir = q.get("dir") ?? "";
  if (folders === undefined) return <div className="library" />;
  const active = folderParam > 0 ? (folders.find(f => f.id === folderParam) ?? null) : (folders.length === 1 ? folders[0]! : null);
  const open = (id: number | null, nextDir: string) => go(folderUrl(id, nextDir, q));
  if (folderParam > 0 && !active) {
    return <div className="library">
      <header className="title"><h1>{t.photos}</h1><TitleEnd>{viewSwitch}</TitleEnd></header>
      <FolderBreadcrumbs folders={folders} active={null} dir="" onOpen={open} />
      <div className="empty"><h2>{t.folderMissing}</h2><Button variant="secondary" onClick={() => open(null, "")}>{t.allFolders}</Button></div>
    </div>;
  }
  if (!active) {
    // 多文件夹最上层有筛选条件时，不列文件夹卡片，直接按全部口径显示全部照片文件夹里符合的照片（与进单个文件夹一致）
    if (any) {
      const scopeMore: Filters = { include_copies: true };
      return <PhotoLibrary key="folders-all-filtered" {...shared} byMonth={false} flat hideYears sort="name" filters={{ ...narrowed, ...scopeMore }}
        title={<><h1>{t.filtered}</h1>{keep("", scopeMore)}</>}
        titleEnd={viewSwitch}
        belowTitle={<><FolderBreadcrumbs folders={folders} active={null} dir="" onOpen={open} /><FilterChips q={q} /></>}
        empty={[t.emptySearch, t.emptyFilterHint]} />;
    }
    const total = folders.reduce((sum, f) => sum + f.photos, 0);
    const hasVideos = folders.some(f => !!f.has_videos);
    return <div className="library">
      <header className="title"><h1>{t.photos}</h1>{total > 0 && <span className="soft num">{hasVideos ? t.items(total) : t.count(total)}</span>}<TitleEnd>{viewSwitch}</TitleEnd></header>
      <FolderBreadcrumbs folders={folders} active={null} dir="" onOpen={open} />
      <FolderRoots folders={folders} onOpen={id => open(id, "")} />
    </div>;
  }
  return <FolderLevel {...shared} q={q} folders={folders} active={active} dir={dir} narrowed={narrowed} any={any} viewSwitch={viewSwitch} keep={keep} onOpen={open} />;
}

function FolderLevel({ q, folders, active, dir, narrowed, any, viewSwitch, keep, onOpen, ...shared }: Shared & { q: URLSearchParams; folders: Folder[]; active: Folder; dir: string; narrowed: Filters; any: boolean; viewSwitch: React.ReactNode; keep(title: string, more?: Filters): React.ReactNode; onOpen(id: number | null, dir: string): void }) {
  const levelKey = `${active.id}\0${dir}`;
  const [state, setState] = useState<{ key: string; data?: FolderChildren; error?: unknown } | null>(() => {
    const cached = folderCache.get(levelKey);
    return cached ? { key: levelKey, data: cached } : null;
  });
  const [reloadTurn, bump] = useState(0);
  // 只依赖原始时间戳字符串，避免 /scan 轮询返回的新对象引用每 2~20 秒反复重拉并重置列表
  const finished = shared.scan?.last_finished?.at ?? shared.uploadRev ?? "";

  useEffect(() => {
    if (any) return;
    const cached = folderCache.get(levelKey);
    if (cached) setState(s => s?.key === levelKey ? s : { key: levelKey, data: cached });
    const stop = new AbortController();
    api.folderChildren(active.id, dir, stop.signal).then(
      data => {
        if (stop.signal.aborted) return;
        putFolderCache(levelKey, data);
        setState({ key: levelKey, data });
      },
      error => { if (!stop.signal.aborted) setState(s => s?.key === levelKey && s.data ? s : { key: levelKey, error }); },
    );
    return () => stop.abort();
  }, [active.id, dir, levelKey, finished, reloadTurn, any]);

  // 有筛选条件时不列子文件夹，直接列出当前文件夹（含更深层）所有符合的照片，保留路径条
  if (any) {
    const scopeMore: Filters = { folder_id: active.id, ...(dir ? { dir, include_subfolders: true } : {}) };
    const offline = active.status === "offline";
    const below = <>
      <FolderBreadcrumbs folders={folders} active={active} dir={dir} onOpen={onOpen} />
      <FilterChips q={q} />
      {offline && <p className="folder-note" role="status">{t.folderOfflineNotice}</p>}
    </>;
    return <PhotoLibrary key={`${levelKey}\0filtered`} {...shared} byMonth={false} flat hideYears sort="name" filters={{ ...narrowed, ...scopeMore }}
      title={<><h1>{t.filtered}</h1>{keep("", scopeMore)}</>}
      titleEnd={viewSwitch}
      belowTitle={below}
      empty={[t.emptySearch, t.emptyFilterHint]} />;
  }

  const current = state?.key === levelKey ? state : (folderCache.has(levelKey) ? { key: levelKey, data: folderCache.get(levelKey) } : null);
  if (!current) {
    return <div className="library">
      <header className="title"><h1>{t.photos}</h1><TitleEnd>{viewSwitch}</TitleEnd></header>
      <FolderBreadcrumbs folders={folders} active={active} dir={dir} onOpen={onOpen} />
    </div>;
  }
  if (current.error || !current.data) {
    return <div className="library">
      <header className="title"><h1>{t.photos}</h1><TitleEnd>{viewSwitch}</TitleEnd></header>
      <FolderBreadcrumbs folders={folders} active={active} dir={dir} onOpen={onOpen} />
      <div className="empty"><h2>{t.loadFailed}</h2><Button variant="secondary" onClick={() => bump(n => n + 1)}>{t.retry}</Button></div>
    </div>;
  }

  const data = current.data;
  const offline = data.status === "offline" || active.status === "offline";
  const hasAnything = data.children.length > 0 || data.direct_photos > 0;
  const below = <>
    <FolderBreadcrumbs folders={folders} active={active} dir={dir} onOpen={onOpen} />
    {offline && hasAnything && <p className="folder-note" role="status">{t.folderOfflineNotice}</p>}
    <SubfolderGrid key={levelKey} items={data.children} onOpen={d => onOpen(active.id, d)} />
  </>;
  const filters: Filters = { folder_id: active.id, dir, include_subfolders: false };
  const playFilters: Filters | undefined = data.children.length > 0 && data.photos > 0
    ? { folder_id: active.id, ...(dir ? { dir } : {}), include_subfolders: true, sort: "name" }
    : undefined;
  return <PhotoLibrary key={levelKey} {...shared} byMonth={false} flat hideYears sort="name" filters={filters}
    playFilters={playFilters}
    title={<h1>{t.photos}</h1>}
    titleEnd={!shared.readonly && data.has_videos ? <>{viewSwitch}<FolderSmallAction folderId={active.id} dir={dir} name={dir ? dir.split("/").at(-1)! : active.name} /></> : viewSwitch}
    totalOverride={data.photos}
    hasVideosOverride={data.has_videos}
    belowTitle={below}
    hideEmpty={data.children.length > 0}
    hidePlay={data.photos === 0}
    empty={!offline && shared.scan?.running ? [t.working_scan, ""] : [t.emptyFolder, offline ? t.folderOfflineNotice : t.emptyFolderHint]} />;
}

const partLabel = (p: UnderstandPart) => ({ person: t.tagPerson, place: t.tagPlace, year: t.tagYear, camera: t.tagCamera, file: t.tagFile }[p.kind](p.label));

function SearchPage({ q, text, scope, scopeName, narrowed, any, by, zoom, ...shared }: Shared & { q: URLSearchParams; text: string; scope: SearchScope | null; scopeName: string | null; narrowed: Filters; any: boolean; by?: Zoom; zoom: React.ReactNode }) {
  const can = useCan();
  const { smart } = shared;
  const plainKey = q.getAll("plain").join("\0");
  const [understood, setUnderstood] = useState<{ key: string; data: UnderstandResult } | null>(null);
  const reqKey = `${text}\0${plainKey}`;
  useEffect(() => {
    if (!text) { go(exitSearchUrl("/search", q), true); return; }
    const stop = new AbortController();
    const plain = plainKey ? plainKey.split("\0") : [];
    api.understand(text, plain, stop.signal).then(
      data => { if (!stop.signal.aborted) setUnderstood({ key: reqKey, data }); },
      () => { if (!stop.signal.aborted) setUnderstood({ key: reqKey, data: { parts: [], rest: text } }); },
    );
    return () => stop.abort();
  }, [text, plainKey, reqKey]);

  const ready = understood?.key === reqKey ? understood.data : null;
  const plan = ready ? buildSearch(ready, scope, narrowed, smart) : null;
  // 按画面找没有先后，年 / 月不适用，网址里也别留着
  const dropBy = !!plan && !plan.byMonth && !!by;
  useEffect(() => { if (dropBy) setParams({ by: null }, true); }, [dropBy]);
  if (!ready || !plan) return <div className="library"><header className="title"><h1>{text}</h1></header></div>;

  const revertHint = smart ? t.asPicture : t.asPlainWord;
  const clearScope = () => go(withoutScopeUrl(q));
  const activeFilters = activeFilterItems(q);
  const chips = (scope || plan.parts.length > 0 || activeFilters.length > 0) ? <div className="search-chips" role="group" aria-label={t.filter}>
    {scope && scopeName && <Button type="button" variant="secondary" size="sm" className="h-7 rounded-full bg-accent px-3 text-[13px] font-medium text-accent-foreground hover:bg-accent/80" aria-label={t.removeScope(scopeName)} title={t.searchEverywhere} onClick={clearScope}>
      <span>{t.onlyIn(scopeName)}</span><X className="size-3.5" aria-hidden="true" />
    </Button>}
    {plan.parts.map(p => <Button key={`${p.kind}:${p.text}`} type="button" variant="secondary" size="sm" className="h-7 rounded-full px-3 text-[13px] font-normal" aria-label={`${partLabel(p)} (${revertHint})`} title={revertHint} onClick={() => go(withPlainUrl(q, p.text))}>
      <span>{partLabel(p)}</span><X className="size-3.5 text-muted-foreground" aria-hidden="true" />
    </Button>)}
    <FilterChipButtons items={activeFilters} />
  </div> : null;

  if (plan.empty) {
    return <div className="library">
      <header className="title"><h1>{text}</h1></header>
      {chips}
      <div className="empty"><h2>{t.emptySearch}</h2><p>{any ? t.emptyFilterHint : t.emptySearchHint}</p>{scope && <Button className="mt-2" onClick={clearScope}>{t.searchEverywhere}</Button>}</div>
    </div>;
  }

  const semanticNotice = emptySearchSemanticNotice(shared.semanticState, shared.readonly, Boolean(ready.rest.trim()));
  const smartTip = semanticNotice === "off"
    ? <p className="text-sm">{t.searchSmartOffPre}<Button asChild variant="link" className="h-auto p-0 text-sm font-normal align-baseline"><a href="/settings#set-smart" onClick={e => { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go("/settings#set-smart"); }}>{t.searchSmartOffLink}</a></Button>{t.searchSmartOffPost}</p>
    : semanticNotice === "preparing"
      ? <p className="text-sm">{t.searchSmartPreparing}</p>
      : null;

  return <PhotoLibrary {...shared} key={JSON.stringify([plan.filters, plan.byMonth])} byMonth={plan.byMonth} filters={plan.filters}
    {...(plan.byMonth && { by, titleEnd: zoom, hideTitleEndWhenEmpty: true })}
    title={<><h1>{text}</h1>{smart && !plan.byMonth && <span className="soft">{t.pictureSearchNote}</span>}{can("albums") && plan.canKeepAlbum && <KeepAlbum title={text} filters={plan.filters} reload={shared.reloadAlbums} put={shared.putAlbum} />}</>}
    belowTitle={chips}
    empty={[t.emptySearch, any ? t.emptyFilterHint : t.emptySearchHint]}
    emptyAction={(smartTip || scope) ? <>{smartTip}{scope && <Button className="mt-2" onClick={clearScope}>{t.searchEverywhere}</Button>}</> : undefined} />;
}

const MANUAL_ALBUM_ORDERS = ["album", "newest", "oldest"] as const;
const AUTO_ALBUM_ORDERS = ["newest", "oldest"] as const;

function TripPage({ q, filters, keep, belowTitle, ...shared }: Shared & { q: URLSearchParams; filters: Filters; keep(title: string): React.ReactNode; belowTitle?: React.ReactNode }) {
  const dated = !!(filters.date_from && filters.date_to);
  useEffect(() => { if (!dated) go("/albums", true); }, [dated]); // 没有日期就不是一次旅行
  const { data: trips } = useAsync(api.trips, []), trip = trips?.find(x => x.from === filters.date_from && x.to === filters.date_to), title = trip?.title ?? t.trip;
  const order = parseOrder(q.get("order"), TRIP_ORDERS, "oldest");
  const orderControl = <OrderSwitch value={order} options={TRIP_ORDERS} onChange={v => setParams({ order: v, photo: null }, true)} />;
  return <PhotoLibrary {...shared} byMonth sort={order} filters={filters} belowTitle={belowTitle} title={trips && <><h1>{title}</h1>{trip && <span className="soft">{span(trip)}</span>}</>} titleEnd={trips && <>{orderControl}{keep(trip ? title : "")}</>} empty={[t.emptySearch, t.emptyFilterHint]} />;
}

function SimilarPage({ to, filters, belowTitle, ...shared }: Shared & { to: number; filters: Filters; belowTitle?: React.ReactNode }) {
  const { data: ref } = useAsync(() => api.photo(to).catch(() => null), [to]);
  const back = () => history.state?.inside ? history.back() : go(`/?photo=${to}`);
  return <PhotoLibrary key={to} {...shared} byMonth={false} filters={{ ...filters, similar_to: to }} belowTitle={belowTitle}
    title={<><button type="button" className="similar-ref" aria-label={t.backToPhoto} title={t.backToPhoto} onClick={back}>{(ref?.small_url ?? ref?.thumb_url) ? <img src={(ref?.small_url ?? ref?.thumb_url)!} alt="" /> : <Images size={20} />}</button><h1>{t.similarTitle}</h1></>}
    empty={[t.similarEmpty, t.similarEmptyHint]} />;
}

function KeepAlbum({ title, filters, reload, put }: { title: string; filters: Filters; reload(): void; put(a: Album): void }) {
  const [naming, name] = useState(false), [error, fail] = useState("");
  return <><Button variant="secondary" className="order-1" title={t.keepHint} onClick={() => name(true)}>{t.keepAlbum}</Button><ErrorMsg>{error}</ErrorMsg>
    {naming && <NameAlbum title={t.keepAlbum} value={title} yes={t.create} onNo={() => name(false)} onYes={value => { name(false); void api.createAutoAlbum(value, filters).then(a => { put(a); reload(); go(`/albums/${a.id}`); }, (e: Error) => fail(e.message)); }} />}</>;
}

function AlbumTitle({ album, todoAlbumId, onTodoAlbumChange, readonly, reload, put }: { album: Album; todoAlbumId: number | null; onTodoAlbumChange(id: number | null): void; readonly?: boolean; reload(): void; put(a: Album): void }) {
  const can = useCan();
  const [doing, act] = useState<"name" | "delete" | "share" | null>(null);
  const shareBtn = useRef<HTMLButtonElement>(null);
  return <><h1>{album.title}</h1>{can("albums") && <span className="tools">
    {!readonly && <Button ref={shareBtn} variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.shareAlbum} title={t.shareAlbum} onClick={() => act("share")}><Share2 className="size-[18px]" /></Button>}
    <Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.rename} title={t.rename} onClick={() => act("name")}><Pencil className="size-[18px]" /></Button>
    {!readonly && <Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.deleteAlbum} title={t.deleteAlbum} onClick={() => act("delete")}><Trash2 className="size-[18px]" /></Button>}
  </span>}
    {doing === "share" && <ShareAlbumDialog album={album} onClose={() => act(null)} returnFocus={shareBtn.current} />}
    {doing === "name" && <NameAlbum title={t.rename} value={album.title} yes={t.save} onNo={() => act(null)} description={album.description ?? ""} onYes={(title, description) => api.editAlbum(album.id, { title, description }).then(a => { act(null); put(a); reload(); })} />}
    {doing === "delete" && <Ask title={t.deleteAlbum} text={t.deleteAlbumAsk(album.title)} yes={t.deleteAlbum} onNo={() => act(null)} onYes={() => { act(null); void api.deleteAlbum(album.id).then(() => { if (album.id === todoAlbumId) onTodoAlbumChange(null); reload(); go("/albums", true); document.querySelector<HTMLElement>("main")?.focus({ preventScroll: true }); }, (e: Error) => toast.error(e.message)); }} />}</>;
}

function AlbumsPage({ albums, archived, todoAlbumId, readonly, error, reload, put }: { albums: Album[] | undefined; archived?: number; todoAlbumId: number | null; readonly?: boolean; error?: unknown; reload(): void; put(a: Album): void }) {
  const can = useCan();
  const [naming, name] = useState(false);
  useEffect(reload, [reload]);
  if (albums === undefined && error) return <div className="page"><div className="empty"><h2>{t.loadFailed}</h2><Button variant="secondary" onClick={reload}>{t.retry}</Button></div></div>;
  return <><Albums albums={albums} archived={archived} todoAlbumId={todoAlbumId} readonly={!can("albums")} onOpen={id => go(`/albums/${id}`)} onArchive={() => go("/archive")} reload={reload} onNew={() => { if (readonly) { go("/"); toast(t.roleNewAlbum); } else name(true); }} />{!readonly && naming && <NameAlbum title={t.newAlbum} yes={t.create} onNo={() => name(false)} onYes={title => { name(false); void api.createAlbum(title).then(a => { put(a); reload(); go(`/albums/${a.id}`); }); }} />}</>;
}

interface LibraryProps extends Shared { filters: Filters; playFilters?: Filters; byMonth: boolean; by?: Zoom; flat?: boolean; compact?: boolean; hideYears?: boolean; sort?: string; title: React.ReactNode; titleEnd?: React.ReactNode; hideTitleEndWhenEmpty?: boolean; hidePlay?: boolean; totalOverride?: number; hasVideosOverride?: boolean; belowTitle?: React.ReactNode; viewerSource?: PhotoSource | null; hideEmpty?: boolean; empty: [string, string]; emptyAction?: React.ReactNode; album?: Album; person?: number; leaveOnUnstar?: boolean }
function PhotoLibrary({ filters, playFilters, byMonth, by, flat, compact, hideYears, sort, title, titleEnd, hideTitleEndWhenEmpty, hidePlay, totalOverride, hasVideosOverride, belowTitle, viewerSource, hideEmpty, empty, emptyAction, album, person, photo, play, albums, reloadAlbums, putAlbum, openRawlab, todoAlbumId, onTodoAlbumChange, onTuckChange, scan, smart, singleFolder, readonly, uploadRev, leaveOnUnstar, onYearChange, onRailChange }: LibraryProps) {
  const can = useCan();
  const effectiveFilters = useMemo(() => ({ ...filters, ...(sort && { sort }) }), [JSON.stringify(filters), sort]);
  const source = useSource(effectiveFilters, byMonth, by, !by && !!(filters.starred || filters.person_id));
  const [picked, setPicked] = useState<Set<number>>(() => new Set()), last = useRef(0);
  const [doing, act] = useState<"choose" | "new" | "place" | "time" | null>(null);
  const [todoBusy, setTodoBusy] = useState(false), todoLock = useRef(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const batchBtn = useRef<HTMLButtonElement>(null), barRef = useRef<HTMLDivElement>(null);
  const canPick = can("star") || can("albums") || can("info");
  const showBar = canPick && picked.size > 0 && !photo && !play;
  // 多选工具条在窄屏或相册里可能折成多行，把实际高度写进 --bar-h 让提示条始终避开它
  useEffect(() => {
    const el = showBar ? barRef.current : null;
    if (!el) { document.documentElement.style.removeProperty("--bar-h"); return; }
    const sync = () => document.documentElement.style.setProperty("--bar-h", `${Math.ceil(el.getBoundingClientRect().height)}px`);
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    return () => { ro.disconnect(); document.documentElement.style.removeProperty("--bar-h"); };
  }, [showBar]);
  useEffect(() => { setPicked(new Set()); }, [source]);
  const say = useCallback((msg: string) => { if (msg) toast(msg); }, []);

  // 整理期间每多出一批就原地刷新一次；看大图、轮播或正在选择时不打扰
  const mark = scan ? `${scan.progress.photos}:${Math.floor((scan.progress.preview?.done ?? 0) / 200)}:${Math.floor((scan.progress.adjust?.done ?? 0) / 50)}:${scan.insight.stage === "adjust"}:${scan.running}:${!!scan.video?.running}` : String(uploadRev ?? ""), seen = useRef("");
  useEffect(() => {
    if (!mark || photo || play || picked.size) return;
    if (seen.current && seen.current !== mark) void source.refresh(new Set(source.sections.filter(s => s.photos.length).map(s => s.key)));
    seen.current = mark;
  }, [mark, photo, play, picked.size, source]);

  const star = useCallback(async (ids: number[], on: boolean) => {
    source.patch(ids, { starred: on });
    viewerSource?.patch(ids, { starred: on });
    try { await api.star(ids, on); if (!on && leaveOnUnstar) source.drop(ids); } catch (e) { source.patch(ids, { starred: !on }); viewerSource?.patch(ids, { starred: !on }); say((e as Error).message); }
  }, [source, viewerSource, leaveOnUnstar, say]);
  const tuckPhotos = useCallback(async (ids: number[], next: boolean) => {
    const changed = ids.filter(id => Boolean((source.find(id) ?? viewerSource?.find(id))?.tucked) !== next); // 撤销时不动本来就归档了的
    source.patch(ids, { tucked: next });
    viewerSource?.patch(ids, { tucked: next });
    try {
      await api.tuck(ids, next);
      const dropHere = !filters.folder_id && !filters.dir && !filters.album_id && !filters.q
        && ((next && (!filters.tucked || filters.tucked === "hide")) || (!next && filters.tucked === "only"));
      const open = new Set(source.sections.filter(s => s.photos.length).map(s => s.key));
      if (dropHere) { source.drop(ids); viewerSource?.drop(ids); }
      onTuckChange?.();
      const undo = async () => {
        try {
          await api.tuck(changed, !next);
          if (dropHere) await source.refresh(open); else source.patch(changed, { tucked: !next });
          onTuckChange?.();
        } catch (e) { say((e as Error).message); }
      };
      toast(next ? t.tuckedDone : t.untuckedDone, changed.length ? { action: { label: t.undo, onClick: () => void undo() } } : undefined);
    } catch (e) {
      source.patch(ids, { tucked: !next }); viewerSource?.patch(ids, { tucked: !next });
      say((e as Error).message);
    }
  }, [source, viewerSource, filters, onTuckChange, say]);
  const toggleTodo = useCallback(async (ids: number[], on: boolean): Promise<number | null> => {
    if (todoLock.current) return null;
    todoLock.current = true;
    setTodoBusy(true);
    try {
      const createAndBind = async () => {
        const created = await api.createAlbum(t.todoAlbum, ids);
        await api.saveSettings({ todo_album_id: created.id });
        putAlbum(created);
        onTodoAlbumChange(created.id);
        reloadAlbums();
        say(t.addedTo(ids.length, created.title));
        return created.id;
      };
      if (on) {
        if (!todoAlbumId) return await createAndBind();
        try {
          const r = await api.addToAlbum(todoAlbumId, ids);
          putAlbum(r);
          reloadAlbums();
          say(r.added > 0 ? t.addedTo(r.added, r.title) : t.alreadyInTodo);
          return todoAlbumId;
        } catch (e) {
          if (e instanceof ApiError && e.status === 404) return await createAndBind();
          throw e;
        }
      }
      if (!todoAlbumId) return null;
      await api.removeFromAlbum(todoAlbumId, ids);
      if (album?.id === todoAlbumId) source.drop(ids);
      reloadAlbums();
      say(t.removedFromTodo);
      return todoAlbumId;
    } catch (e) {
      say((e as Error).message);
      return null;
    } finally {
      todoLock.current = false;
      setTodoBusy(false);
    }
  }, [todoAlbumId, album, source, putAlbum, onTodoAlbumChange, reloadAlbums, say]);
  const pick = useCallback((id: number, range: boolean) => {
    const from = last.current;
    last.current = id;
    setPicked(old => {
      const next = new Set(old);
      if (range && from) {
        const all = source.sections.flatMap(s => s.photos), a = all.findIndex(p => p.id === from), b = all.findIndex(p => p.id === id);
        if (a >= 0 && b >= 0) { for (const p of all.slice(Math.min(a, b), Math.max(a, b) + 1)) next.add(p.id); return next; }
      }
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }, [source]);
  const pickMany = useCallback((list: number[], on: boolean) => setPicked(old => { const next = new Set(old); for (const id of list) on ? next.add(id) : next.delete(id); return next; }), []);
  const openPhoto = useCallback((id: number) => setParams({ photo: String(id) }), []);
  const starOne = useCallback((p: Photo) => void star([p.id], !p.starred), [star]);
  useEffect(() => {
    if (!picked.size || photo || play) return;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.defaultPrevented) setPicked(new Set()); };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [picked.size, photo, play]);

  const finishBatch = useCallback(async (res: CorrectResult) => {
    act(null);
    if (res.changed === 0 && res.skipped === 0) {
      toast(t.batchResetNone);
      return;
    }
    const open = new Set(source.sections.filter(s => s.photos.length).map(s => s.key));
    const msg = res.changed > 0
      ? (res.skipped > 0 ? t.batchDoneSkipped(res.changed, res.skipped) : t.batchDone(res.changed))
      : t.batchOnlySkipped(res.skipped);
    const undo = async () => {
      try {
        await api.correct({ before: res.before });
        const openNow = new Set(source.sections.filter(s => s.photos.length).map(s => s.key));
        await source.refresh(openNow);
        reloadAlbums();
        toast(t.batchUndone);
      } catch (e) { say((e as Error).message); }
    };
    setPicked(new Set());
    toast(msg, res.before.length ? { action: { label: t.undo, onClick: () => void undo() } } : undefined);
    if (res.changed > 0) {
      await source.refresh(open);
      reloadAlbums();
    }
  }, [source, reloadAlbums, say]);
  const resetBatch = useCallback(async (targetIds: number[]) => {
    if (batchBusy || !targetIds.length) return;
    setBatchBusy(true);
    try {
      await finishBatch(await api.correct({ photo_ids: targetIds, reset: true }));
    } catch (e) {
      say((e as Error).message);
    } finally {
      setBatchBusy(false);
    }
  }, [batchBusy, finishBatch, say]);

  // 照片墙的快捷键：对准键盘停着的那张，没有就是鼠标下面那张
  const onWall = useRef<(e: KeyboardEvent) => void>(() => {});
  onWall.current = e => {
    if (photo || play || compact || by || source.state !== "ready" || !source.total || typing(e) || e.altKey) return;
    const key = e.key.toLowerCase();
    if (key === "a" && (e.metaKey || e.ctrlKey) && !e.shiftKey && canPick) {
      e.preventDefault();
      if (source.total > 2000) { say(t.tooManyToPick); return; }
      void (async () => {
        for (const s of [...source.sections]) while (!s.done && !s.failed) await source.more(s, 500);
        if (source.sections.some(s => s.failed)) say(t.loadFailed);
        pickMany(source.sections.flatMap(s => s.photos.map(p => p.id)), true);
      })();
      return;
    }
    if (e.metaKey || e.ctrlKey || e.repeat || key !== "x" && key !== "s") return;
    if (key === "s" && picked.size && can("star")) { e.preventDefault(); void star(ids, !allStarred); return; }
    const el = document.activeElement?.closest<HTMLElement>(".tile[data-id]") ?? document.querySelector<HTMLElement>(".tile[data-id]:hover"), item = el && source.find(Number(el.dataset.id));
    if (!item) return;
    if (key === "s" && can("star")) { e.preventDefault(); starOne(item); }
    if (key === "x" && canPick) { e.preventDefault(); pick(item.id, false); }
  };
  useEffect(() => { const on = (e: KeyboardEvent) => onWall.current(e); addEventListener("keydown", on); return () => removeEventListener("keydown", on); }, []);

  const ids = [...picked], allStarred = ids.length > 0 && ids.every(id => source.find(id)?.starred), allTucked = ids.length > 0 && ids.every(id => source.find(id)?.tucked);
  const firstUnselected = album && source.sections[0]?.photos.find(p => !picked.has(p.id));
  const move = async (before: number | null) => {
    if (!album) return;
    try {
      putAlbum(await api.moveInAlbum(album.id, ids, before));
      setPicked(new Set());
      await source.refresh(new Set([""]));
    } catch (e) { say((e as Error).message); }
  };
  const rawlabPhotos = openRawlab ? ids.filter(id => {
    const item = source.find(id);
    return item && !item.video;
  }) : [];
  const inTodoAlbum = !!(album && todoAlbumId && album.id === todoAlbumId);
  const put = async (a: Album) => { act(null); try { const r = await api.addToAlbum(a.id, ids); say(t.addedTo(r.added, a.title)); setPicked(new Set()); reloadAlbums(); } catch (e) { say((e as Error).message); } };
  const none = source.state === "ready" && !source.total;
  const here = useLocation(), inTrip = here.path === "/trip", narrowedBy = countActiveFilters(here.query, inTrip);
  const checkingPersonTucked = Boolean(person && none && !filters.tucked && !Object.keys(filters).some(k => k !== "person_id" && filters[k] !== undefined));
  const [personTucked, setPersonTucked] = useState<boolean | null>(null);
  useEffect(() => {
    if (!checkingPersonTucked || !person) { setPersonTucked(null); return; }
    const stop = new AbortController();
    setPersonTucked(null);
    api.photos({ person_id: person, tucked: "only", limit: 1 }, stop.signal).then(
      r => { if (!stop.signal.aborted) setPersonTucked((r.total ?? 0) > 0); },
      () => { if (!stop.signal.aborted) setPersonTucked(false); },
    );
    return () => stop.abort();
  }, [checkingPersonTucked, person]);
  const emptyText = personTucked ? [t.emptyPersonTucked, ""] : empty;
  const hasYears = byMonth && !flat && !hideYears && new Set(source.sections.map(s => s.key.slice(0, 4))).size >= 2;
  useEffect(() => {
    if (!byMonth || flat || hideYears) onRailChange?.(false);
    else if (source.state === "ready") onRailChange?.(hasYears);
  }, [byMonth, flat, hideYears, source.state, hasYears, onRailChange]);
  useEffect(() => () => onRailChange?.(false), [onRailChange]);
  const failText = source.error instanceof ApiError && source.error.code === "photo_not_ready" ? t.similarNotReady
    : source.error instanceof ApiError && source.error.code === "semantic_unavailable" ? t.semanticPreparing : t.loadFailed;
  const shownTotal = totalOverride ?? (source.state === "ready" ? source.total : undefined);
  const shownHasVideos = hasVideosOverride ?? source.hasVideos;
  const showPlay = !compact && !hidePlay && (!none || !!playFilters) && source.state !== "failed";
  const playBtn = showPlay ? <Button variant="secondary" className="max-[760px]:h-10" onClick={() => { enterFullscreen(); setParams({ play: "1", photo: null }); }}><Play className="size-4" aria-hidden="true" />{t.play}</Button> : null;
  const endContent = (titleEnd && !(hideTitleEndWhenEmpty && none)) || playBtn
    ? <TitleEnd stay={compact}>{playBtn}{titleEnd && !(hideTitleEndWhenEmpty && none) && titleEnd}</TitleEnd>
    : null;
  return <div className={hasYears ? "library has-years" : "library"}>
    {title && <header className="title">{title}{shownTotal !== undefined && shownTotal > 0 && <span className="soft num">{shownHasVideos ? t.items(shownTotal) : t.count(shownTotal)}</span>}{endContent}</header>}
    {belowTitle}
    {source.state === "failed" && <div className="empty"><h2>{failText}</h2><Button variant="secondary" onClick={() => void source.start()}>{t.retry}</Button></div>}
    {none && !hideEmpty && (!checkingPersonTucked || personTucked !== null) && <div className="empty"><h2>{emptyText[0]}</h2>{emptyText[1] && <p>{emptyText[1]}</p>}{!compact && narrowedBy > 0 && <Button variant="secondary" className="mt-2" onClick={() => setParams(clearFilters(inTrip), true)}>{t.dropFilters}</Button>}{emptyAction}</div>}
    {source.state === "ready" && !none && by && <Overview key={by} source={source} by={by} label={t.photos} onYearChange={onYearChange} />}
    {source.state === "ready" && !none && !by && <Wall source={source} picked={picked} label={t.photos} flat={flat} compact={compact} hideYears={hideYears} readonly={!canPick} onYearChange={onYearChange} onOpen={openPhoto} onPick={pick} onPickMany={compact ? undefined : pickMany} onFrame={setPicked} onStar={starOne} />}
    {source.state === "ready" && source.lessSimilar > 0 && <p className="less"><Button variant="secondary" onClick={() => source.showLessSimilar()}>{t.lessSimilar(source.lessSimilar)}</Button></p>}
    {showBar && <div ref={barRef} className="bar" role="toolbar" aria-label={t.selected(picked.size)}><b>{t.selected(picked.size)}</b>
      {can("star") && <Button variant="secondary" onClick={() => void star(ids, !allStarred)}>{allStarred ? <StarOff className="size-4" /> : <Star className="size-4" />}{allStarred ? t.unstar : t.star}</Button>}
      {!readonly && <Button variant="secondary" disabled={todoBusy} onClick={() => void toggleTodo(ids, !inTodoAlbum).then(tid => { if (tid) setPicked(new Set()); })}><ListTodo className="size-4" />{inTodoAlbum ? t.removeFromTodo : t.addToTodo}</Button>}
      {openRawlab && rawlabPhotos.length > 0 && <Button variant="secondary" onClick={() => openRawlab(rawlabPhotos)}><SquarePen className="size-4" />{t.openRawlab}</Button>}
      {can("albums") && <Button variant="secondary" onClick={() => act("choose")}><AlbumIcon className="size-4" />{t.addToAlbum}</Button>}
      {can("info") && <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button ref={batchBtn} variant="secondary" disabled={batchBusy}><CalendarClock className="size-4" aria-hidden="true" />{t.batchEdit}<ChevronDown className="size-3.5" aria-hidden="true" /></Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" className="data-[state=closed]:animate-none">
          <DropdownMenuItem className="gap-2 py-2 text-[14px]" onSelect={() => act("place")}><MapPin className="size-4" aria-hidden="true" />{t.batchPlace}</DropdownMenuItem>
          <DropdownMenuItem className="gap-2 py-2 text-[14px]" onSelect={() => act("time")}><Clock className="size-4" aria-hidden="true" />{t.batchTime}</DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem className="gap-2 py-2 text-[14px]" onSelect={() => void resetBatch(ids)}><RotateCcw className="size-4" aria-hidden="true" />{t.batchReset}</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>}
      {can("download") && <Button variant="secondary" title={t.downloadPickedHint} onClick={() => ids.length > 500 ? say(t.downloadTooMany) : void downloadUrl(`/api/v1/photos/download?ids=${ids.join(",")}`)}><Download className="size-4" />{t.downloadPicked}</Button>}
      {!readonly && <Button variant="secondary" onClick={() => void tuckPhotos(ids, !allTucked).then(() => setPicked(new Set()))}>{allTucked ? <ArchiveRestore className="size-4" /> : <Archive className="size-4" />}{allTucked ? t.untuck : t.tuck}</Button>}
      {can("albums") && album && picked.size === 1 && <Button variant="secondary" onClick={() => void api.editAlbum(album.id, { cover_photo_id: ids[0]! }).then(a => { putAlbum(a); reloadAlbums(); setPicked(new Set()); say(t.coverSet); }, (e: Error) => say(e.message))}><ImageIcon className="size-4" />{t.setCover}</Button>}
      {can("albums") && album && sort === "album" && <>
        <Button variant="secondary" disabled={!firstUnselected} onClick={() => firstUnselected && void move(firstUnselected.id)}>{t.albumFirst}</Button>
        <Button variant="secondary" onClick={() => void move(null)}>{t.albumLast}</Button>
      </>}
      {can("albums") && album && !inTodoAlbum && <Button variant="secondary" onClick={() => void api.removeFromAlbum(album.id, ids).then(() => { source.drop(ids); setPicked(new Set()); reloadAlbums(); }, (e: Error) => say(e.message))}>{t.removeFromAlbum}</Button>}
      {!readonly && person && <Button variant="secondary" onClick={() => void api.notPerson(person, ids).then(() => { source.drop(ids); setPicked(new Set()); }, (e: Error) => say(e.message))}><UserRoundX className="size-4" />{t.notThisPerson}</Button>}
      <Button variant="ghost" size="icon" className="size-9 rounded-full" aria-label={t.cancelSelect} title={t.cancelSelect} onClick={() => setPicked(new Set())}><X className="size-[19px]" /></Button></div>}
    {doing === "choose" && <ChooseAlbum albums={(albums ?? []).filter(a => !a.filters)} onNo={() => act(null)} onNew={() => act("new")} onChoose={a => void put(a)} />}
    {doing === "new" && <NameAlbum title={t.newAlbum} yes={t.create} onNo={() => act(null)} onYes={name => { act(null); void api.createAlbum(name, ids).then(a => { putAlbum(a); say(t.addedTo(ids.length, a.title)); setPicked(new Set()); reloadAlbums(); }, (e: Error) => say(e.message)); }} />}
    {doing === "place" && <BatchPlaceDialog ids={ids} onDone={res => void finishBatch(res)} onClose={() => act(null)} returnFocus={batchBtn.current} />}
    {doing === "time" && <BatchTimeDialog ids={ids} times={ids.map(id => source.find(id)?.taken.at).filter((x): x is string => Boolean(x))} onDone={res => void finishBatch(res)} onClose={() => act(null)} returnFocus={batchBtn.current} />}
    {photo > 0 && <Suspense><Viewer id={photo} openRawlab={openRawlab} source={viewerSource ?? source} canFindSimilar={smart} singleFolder={singleFolder} todoAlbumId={todoAlbumId} readonly={readonly} onMove={id => setParams({ photo: String(id) }, true)} onClose={() => history.state?.inside ? history.back() : setParams({ photo: null, mem: null }, true)} onStar={p => void star([p.id], !p.starred)} onTodo={(pid, on) => toggleTodo([pid], on)} onTuck={(pid, next) => tuckPhotos([pid], next)} /></Suspense>}
    {!compact && play && <Suspense><Slideshow filters={playFilters ?? effectiveFilters} onClose={() => history.state?.inside ? history.back() : setParams({ play: null }, true)} /></Suspense>}
  </div>;
}

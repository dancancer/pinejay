import { Album as AlbumIcon, Images, ListFilter, Map as MapIcon, Pencil, Search, Settings as Gear, Star, StarOff, Trash2, UserRoundX, UsersRound, X } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, signedOut } from "./api";
import { Ask, ChooseAlbum, NameAlbum } from "./Dialog";
import { Guard } from "./Guard";
import { t } from "./i18n";
import { go, setParams, useAlbums, useAsync, useLocation, useScan, useSource } from "./lib/hooks";
import { size } from "./lib/size";
import { readPalette, readTheme, resolveTheme, savePalette, saveTheme, type Palette, type Theme } from "./lib/theme";
import type { Album, Facets, Filters, Photo, Scan } from "./types";
import { Viewer } from "./Viewer";
import { span, Albums } from "./views/Albums";
import { Copies } from "./views/Copies";
import { People, PersonTitle } from "./views/People";
import { Settings, SignIn, Welcome } from "./views/Settings";
import { Wall } from "./Wall";

const MapView = lazy(() => import("./views/MapView").then(m => ({ default: m.MapView })));
const dark = matchMedia("(prefers-color-scheme: dark)");

function useTheme() {
  const [theme, set] = useState<Theme>(readTheme);
  const [palette, setPal] = useState<Palette>(readPalette);
  const [system, setSystem] = useState(dark.matches);
  useEffect(() => { const on = () => setSystem(dark.matches); dark.addEventListener("change", on); return () => dark.removeEventListener("change", on); }, []);
  const now = resolveTheme(theme, system);
  document.documentElement.dataset.theme = now;
  document.documentElement.dataset.palette = palette;
  return {
    theme, now, palette,
    setTheme: (v: Theme) => { saveTheme(v); set(v); },
    setPalette: (v: Palette) => { savePalette(v); setPal(v); },
  };
}

export function App() {
  const { data: session, reload } = useAsync(api.session, []);
  const theme = useTheme();
  useEffect(() => { signedOut.addEventListener("change", reload); return () => signedOut.removeEventListener("change", reload); }, [reload]);
  if (!session) return null;
  if (!session.authenticated) return session.mode === "password" ? <SignIn onDone={reload} /> : <div className="welcome"><img src="/icon-256.png" width={96} height={96} alt="" /><h1>Pinejay</h1><p>{t.offline}</p></div>;
  return <Main mode={session.mode} {...theme} />;
}

const NAV = [["/", "photos", Images], ["/map", "map", MapIcon], ["/people", "people", UsersRound], ["/albums", "albums", AlbumIcon], ["/starred", "starred", Star]] as const;

function Main({ mode, theme, now, palette, setTheme, setPalette }: { mode: string } & ReturnType<typeof useTheme>) {
  const { path, query: q } = useLocation();
  const { scan, lost, poke } = useScan();
  const { data: library, reload: reloadLibrary } = useAsync(api.library, []);
  const { data: folders, reload: reloadFolders } = useAsync(api.folders, []);
  const { albums, reload: reloadAlbums } = useAlbums();
  const changed = useCallback(() => { reloadFolders(); reloadLibrary(); void poke(); }, [reloadFolders, reloadLibrary, poke]);

  const albumId = Number(/^\/albums\/(\d+)$/.exec(path)?.[1] ?? 0);
  const personId = Number(/^\/people\/(\d+)$/.exec(path)?.[1] ?? 0);
  const text = path === "/search" ? q.get("q") ?? "" : "";
  const smart = library?.features.semantic_search === "ready", byPicture = smart && q.get("by") !== "words";
  const photo = Number(q.get("photo") ?? 0);
  if (folders && !folders.length && path !== "/settings") return <Welcome onDone={() => { changed(); go("/"); }} />;

  const open = path === "/" ? "photos" : path.startsWith("/albums") || path === "/trip" ? "albums" : path.startsWith("/people") ? "people" : path === "/copies" ? "settings" : path.slice(1);
  const area = q.get("area");
  const wall = path === "/" || path === "/trip" || path === "/starred" || albumId > 0 || personId > 0 || path === "/search" && !!text;
  return <div className="app">
    <nav className="side" aria-label={t.mainNav}>
      <a className="brand" href="/" onClick={e => { e.preventDefault(); go("/"); }}><img src="/icon-64.png" width={30} height={30} alt="" /><b>{t.photos === "照片" ? "松鸦" : "Pinejay"}</b></a>
      {NAV.map(([href, name, Icon]) => <a key={href} href={href} aria-current={open === name ? "page" : undefined} onClick={e => { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go(href); }}><Icon size={20} strokeWidth={1.8} /><span>{t[name]}</span></a>)}
      <span className="grow" />
      <Status scan={scan} lost={lost} />
      <a href="/settings" aria-current={open === "settings" ? "page" : undefined} onClick={e => { e.preventDefault(); go("/settings"); }}><Gear size={20} strokeWidth={1.8} /><span>{t.settings}</span></a>
    </nav>
    <main>
      <TopBar key={text} text={text} filterable={wall} />
      <Guard key={path}>{path === "/map" ? <Suspense><MapView theme={now} relief={scan ? scan.relief.top : lost === null ? undefined : 0} area={area} setArea={a => setParams({ area: a, photo: null })}>{area && <PhotoLibrary key={area} filters={{ bbox: area }} byMonth={false} sort="newest" {...{ photo, albums, reloadAlbums, scan }} title={<h1>{t.here}</h1>} empty={["", ""]} />}</MapView></Suspense>
        : path === "/settings" ? <div className="scroll" data-scroll><Settings {...{ theme, setTheme, palette, setPalette, mode, library, changed, scan }} /></div>
        : path === "/copies" ? <div className="scroll" data-scroll><Copies /></div>
        : path === "/people" ? <div className="scroll" data-scroll><People {...{ library, scan, changed }} /></div>
        : path === "/albums" ? <div className="scroll" data-scroll><AlbumsPage albums={albums} reload={reloadAlbums} /></div>
        : <div className="scroll" data-scroll><PhotoPage key={path} {...{ path, q, albumId, personId, text, smart, byPicture, photo, albums, reloadAlbums, scan }} /></div>}</Guard>
    </main>
  </div>;
}

function Status({ scan, lost }: { scan: Scan | null; lost: boolean | null }) {
  if (lost) return <p className="status" role="status">{t.offline}</p>;
  if (!scan) return null;
  const stage = scan.running ? scan.stage : scan.insight.running ? scan.insight.stage : scan.relief.download ? "relief" : null;
  if (!stage) return null;
  const got = stage === "embed" ? scan.insight.semantic_download : stage === "relief" ? scan.relief.download : null;
  const label = t[`working_${got && stage === "embed" ? "download" : stage}` as "working"] ?? t.working, p = got ?? scan.progress[stage as "meta"] as { done?: number; total?: number } | undefined, say = (n: number) => got ? size(n) : n.toLocaleString();
  return <div className="status" role="status"><b>{label}</b>{!!p?.total && <><progress max={p.total} value={p.done ?? 0} aria-label={label} /><span className="num">{say(p.done ?? 0)} / {say(p.total)}</span></>}<span>{t.usable}</span></div>;
}

function TopBar({ text, filterable }: { text: string; filterable: boolean }) {
  const [value, set] = useState(text), input = useRef<HTMLInputElement>(null);
  const { query: q } = useLocation();
  const [open, show] = useState(false), box = useRef<HTMLDivElement>(null);
  const n = ["camera", "lens", "raw", "from", "to"].filter(k => q.get(k)).length;
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "/" && !(e.target as HTMLElement).closest("input,textarea,select,dialog")) { e.preventDefault(); input.current?.focus(); } if (e.key === "Escape") show(false); };
    const out = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) show(false); };
    addEventListener("keydown", key); addEventListener("pointerdown", out);
    return () => { removeEventListener("keydown", key); removeEventListener("pointerdown", out); };
  }, []);
  return <div className="top">
    <form className="search" role="search" onSubmit={e => { e.preventDefault(); const v = value.trim(); go(v ? `/search?q=${encodeURIComponent(v)}` : "/"); input.current?.blur(); }}>
      <Search size={19} aria-hidden="true" /><input ref={input} type="search" enterKeyHint="search" aria-label={t.searchLabel} placeholder={t.searchHint} value={value} onChange={e => set(e.target.value)} />
      {value && <button type="button" aria-label={t.clear} onClick={() => { set(""); if (text) go("/"); else input.current?.focus(); }}><X size={17} /></button>}
    </form>
    {filterable && <div className="filter" ref={box}><button className={n ? "ib on" : "ib"} aria-label={n ? `${t.filter} ${n}` : t.filter} title={t.filter} aria-expanded={open} onClick={() => show(v => !v)}><ListFilter size={20} />{n > 0 && <i>{n}</i>}</button>{open && <FilterPanel q={q} n={n} />}</div>}
  </div>;
}

function FilterPanel({ q, n }: { q: URLSearchParams; n: number }) {
  const { data } = useAsync<Facets>(api.facets, []);
  const pick = (key: string, any: string, list?: { value: string | number; count: number }[]) => <select value={q.get(key) ?? ""} onChange={e => setParams({ [key]: e.target.value }, true)}><option value="">{any}</option>
    {q.get(key) && !list && <option>{q.get(key)}</option>}{list?.map(o => <option key={o.value} value={o.value}>{o.value}（{o.count.toLocaleString()}）</option>)}</select>;
  return <div className="panel" role="group" aria-label={t.filter}>
    <label>{t.camera}{pick("camera", t.anyCamera, data?.cameras)}</label><label>{t.lens}{pick("lens", t.anyLens, data?.lenses)}</label>
    <div className="two"><label>{t.from}<input type="date" value={q.get("from") ?? ""} max={q.get("to") ?? undefined} onChange={e => setParams({ from: e.target.value }, true)} /></label><label>{t.to}<input type="date" value={q.get("to") ?? ""} min={q.get("from") ?? undefined} onChange={e => setParams({ to: e.target.value }, true)} /></label></div>
    <label className="line"><input type="checkbox" checked={q.get("raw") === "1"} onChange={e => setParams({ raw: e.target.checked ? "1" : null }, true)} />{t.onlyRaw}</label>
    {n > 0 && <button className="btn" onClick={() => setParams({ camera: null, lens: null, raw: null, from: null, to: null }, true)}>{t.reset}</button>}
  </div>;
}

interface Shared { photo: number; albums: Album[] | undefined; reloadAlbums(): void; scan: Scan | null }
function PhotoPage({ path, q, albumId, personId, text, smart, byPicture, ...shared }: Shared & { path: string; q: URLSearchParams; albumId: number; personId: number; text: string; smart: boolean; byPicture: boolean }) {
  const narrowed: Filters = { camera: q.get("camera") ?? undefined, lens: q.get("lens") ?? undefined, has_raw: q.get("raw") === "1" || undefined, date_from: q.get("from") ?? undefined, date_to: q.get("to") ?? undefined };
  const any = Object.values(narrowed).some(Boolean), album = shared.albums?.find(a => a.id === albumId);
  const [merged, again] = useState(0); // 合并后照片变多了，重新取一遍
  if (path === "/starred") return <PhotoLibrary {...shared} byMonth filters={{ ...narrowed, starred: true }} title={<h1>{t.starred}</h1>} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.emptyStar, t.emptyStarHint]} leaveOnUnstar />;
  const keep = (title: string, more: Filters = {}) => <KeepAlbum title={title} filters={Object.fromEntries(Object.entries({ ...narrowed, ...more }).filter(([, v]) => v !== undefined))} reload={shared.reloadAlbums} />;
  if (path === "/trip") return <TripPage {...shared} filters={narrowed} keep={keep} />;
  if (albumId) return <PhotoLibrary {...shared} byMonth={!!album?.filters} sort={album?.filters ? undefined : "album"} filters={{ ...narrowed, album_id: albumId }} album={album?.filters ? undefined : album} title={album ? <AlbumTitle album={album} reload={shared.reloadAlbums} /> : null} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.emptyAlbum, t.emptyAlbumHint]} />;
  if (personId) return <PhotoLibrary key={merged} {...shared} byMonth filters={{ ...narrowed, person_id: personId }} person={personId} title={<PersonTitle id={personId} onMerged={() => again(n => n + 1)} />} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.noPreview, ""]} />;
  if (path === "/search") return <PhotoLibrary {...shared} key={text + byPicture} byMonth={!byPicture} filters={{ ...narrowed, ...(byPicture ? { semantic: text } : { q: text }) }} empty={[t.emptySearch, any ? t.emptyFilterHint : t.emptySearchHint]}
    title={<><h1>{text}</h1>{smart && <div className="seg" role="group">{([["picture", t.byPicture], ["words", t.byWords]] as const).map(([v, name]) => <button key={v} aria-pressed={(v === "picture") === byPicture} onClick={() => setParams({ by: v === "words" ? v : null, photo: null }, true)}>{name}</button>)}</div>}{!byPicture && keep(text, { q: text })}</>} />;
  return <PhotoLibrary {...shared} byMonth filters={narrowed} title={any ? <><h1>{t.filtered}</h1>{keep("")}</> : null} empty={any ? [t.emptySearch, t.emptyFilterHint] : [t.emptyLibrary, t.emptyLibraryHint]} />;
}

function TripPage({ filters, keep, ...shared }: Shared & { filters: Filters; keep(title: string): React.ReactNode }) {
  const { data: trips } = useAsync(api.trips, []), trip = trips?.find(x => x.from === filters.date_from && x.to === filters.date_to), title = trip?.title ?? t.trip;
  return <PhotoLibrary {...shared} byMonth filters={filters} title={trips && <><h1>{title}</h1>{trip && <span className="soft">{span(trip)}</span>}{keep(trip ? title : "")}</>} empty={[t.emptySearch, t.emptyFilterHint]} />;
}

function KeepAlbum({ title, filters, reload }: { title: string; filters: Filters; reload(): void }) {
  const [naming, name] = useState(false), [error, fail] = useState("");
  return <><button className="btn" title={t.keepHint} onClick={() => name(true)}>{t.keepAlbum}</button>{error && <span className="err" role="alert">{error}</span>}
    {naming && <NameAlbum title={t.keepAlbum} value={title} yes={t.create} onNo={() => name(false)} onYes={value => { name(false); void api.createAutoAlbum(value, filters).then(a => { reload(); go(`/albums/${a.id}`); }, (e: Error) => fail(e.message)); }} />}</>;
}

function AlbumTitle({ album, reload }: { album: Album; reload(): void }) {
  const [doing, act] = useState<"name" | "delete" | null>(null);
  return <><h1>{album.title}</h1><span className="tools"><button className="ib" aria-label={t.rename} title={t.rename} onClick={() => act("name")}><Pencil size={18} /></button><button className="ib" aria-label={t.deleteAlbum} title={t.deleteAlbum} onClick={() => act("delete")}><Trash2 size={18} /></button></span>
    {doing === "name" && <NameAlbum title={t.rename} value={album.title} yes={t.save} onNo={() => act(null)} onYes={title => { act(null); void api.editAlbum(album.id, { title }).then(reload); }} />}
    {doing === "delete" && <Ask title={t.deleteAlbum} text={t.deleteAlbumAsk(album.title)} yes={t.deleteAlbum} onNo={() => act(null)} onYes={() => { act(null); void api.deleteAlbum(album.id).then(() => { reload(); go("/albums", true); }); }} />}</>;
}

function AlbumsPage({ albums, reload }: { albums: Album[] | undefined; reload(): void }) {
  const [naming, name] = useState(false);
  useEffect(reload, [reload]);
  return <><Albums albums={albums} onOpen={id => go(`/albums/${id}`)} onNew={() => name(true)} />{naming && <NameAlbum title={t.newAlbum} yes={t.create} onNo={() => name(false)} onYes={title => { name(false); void api.createAlbum(title).then(a => { reload(); go(`/albums/${a.id}`); }); }} />}</>;
}

interface LibraryProps extends Shared { filters: Filters; byMonth: boolean; sort?: string; title: React.ReactNode; empty: [string, string]; album?: Album; person?: number; leaveOnUnstar?: boolean }
function PhotoLibrary({ filters, byMonth, sort, title, empty, album, person, photo, albums, reloadAlbums, scan, leaveOnUnstar }: LibraryProps) {
  const source = useSource(useMemo(() => ({ ...filters, ...(sort && { sort }) }), [JSON.stringify(filters), sort]), byMonth);
  const [picked, setPicked] = useState<Set<number>>(() => new Set()), last = useRef(0);
  const [doing, act] = useState<"choose" | "new" | null>(null), [message, say] = useState("");
  useEffect(() => { setPicked(new Set()); }, [source]);
  useEffect(() => { if (!message) return; const h = setTimeout(() => say(""), 3500); return () => clearTimeout(h); }, [message]);

  // 整理期间每多出一批就原地刷新一次；看大图或正在选择时不打扰
  const mark = scan ? `${scan.progress.photos}:${Math.floor((scan.progress.preview?.done ?? 0) / 200)}:${Math.floor((scan.progress.adjust?.done ?? 0) / 50)}:${scan.insight.stage === "adjust"}:${scan.running}` : "", seen = useRef("");
  useEffect(() => {
    if (!mark || photo || picked.size) return;
    if (seen.current && seen.current !== mark) void source.refresh(new Set(source.sections.filter(s => s.photos.length).map(s => s.key)));
    seen.current = mark;
  }, [mark, photo, picked.size, source]);

  const star = useCallback(async (ids: number[], on: boolean) => {
    source.patch(ids, { starred: on });
    try { await api.star(ids, on); if (!on && leaveOnUnstar) source.drop(ids); } catch (e) { source.patch(ids, { starred: !on }); say((e as Error).message); }
  }, [source, leaveOnUnstar]);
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
  const openPhoto = useCallback((id: number) => setParams({ photo: String(id) }), []);
  const starOne = useCallback((p: Photo) => void star([p.id], !p.starred), [star]);
  useEffect(() => {
    if (!picked.size || photo) return;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape" && !document.querySelector("dialog[open]")) setPicked(new Set()); };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [picked.size, photo]);

  const ids = [...picked], allStarred = ids.length > 0 && ids.every(id => source.find(id)?.starred);
  const put = async (a: Album) => { act(null); try { const r = await api.addToAlbum(a.id, ids); say(t.addedTo(r.added, a.title)); setPicked(new Set()); reloadAlbums(); } catch (e) { say((e as Error).message); } };
  const none = source.state === "ready" && !source.total;
  return <div className="library">
    {title && <header className="title">{title}{source.state === "ready" && !none && <span className="soft">{t.count(source.total)}</span>}</header>}
    {source.state === "failed" && <div className="empty"><h2>{t.loadFailed}</h2><button className="btn" onClick={() => void source.start()}>{t.retry}</button></div>}
    {none && <div className="empty"><h2>{empty[0]}</h2><p>{empty[1]}</p></div>}
    {source.state === "ready" && !none && <Wall source={source} picked={picked} label={t.photos} onOpen={openPhoto} onPick={pick} onStar={starOne} />}
    {source.state === "ready" && source.lessSimilar > 0 && <p className="less"><button className="btn" onClick={() => source.showLessSimilar()}>{t.lessSimilar(source.lessSimilar)}</button></p>}
    {picked.size > 0 && !photo && <div className="bar" role="toolbar" aria-label={t.selected(picked.size)}><b>{t.selected(picked.size)}</b>
      <button className="btn" onClick={() => void star(ids, !allStarred)}>{allStarred ? <StarOff size={17} /> : <Star size={17} />}{allStarred ? t.unstar : t.star}</button>
      <button className="btn" onClick={() => act("choose")}><AlbumIcon size={17} />{t.addToAlbum}</button>
      {album && <button className="btn" onClick={() => void api.removeFromAlbum(album.id, ids).then(() => { source.drop(ids); setPicked(new Set()); reloadAlbums(); }, (e: Error) => say(e.message))}>{t.removeFromAlbum}</button>}
      {person && <button className="btn" onClick={() => void api.notPerson(person, ids).then(() => { source.drop(ids); setPicked(new Set()); }, (e: Error) => say(e.message))}><UserRoundX size={17} />{t.notThisPerson}</button>}
      <button className="ib" aria-label={t.cancelSelect} title={t.cancelSelect} onClick={() => setPicked(new Set())}><X size={19} /></button></div>}
    {doing === "choose" && <ChooseAlbum albums={(albums ?? []).filter(a => !a.filters)} onNo={() => act(null)} onNew={() => act("new")} onChoose={a => void put(a)} />}
    {doing === "new" && <NameAlbum title={t.newAlbum} yes={t.create} onNo={() => act(null)} onYes={name => { act(null); void api.createAlbum(name, ids).then(a => { say(t.addedTo(ids.length, a.title)); setPicked(new Set()); reloadAlbums(); }, (e: Error) => say(e.message)); }} />}
    <div className="toast" role="status">{message}</div>
    {photo > 0 && <Viewer id={photo} source={source} onMove={id => setParams({ photo: String(id) }, true)} onClose={() => history.state?.inside ? history.back() : setParams({ photo: null }, true)} onStar={p => void star([p.id], !p.starred)} />}
  </div>;
}

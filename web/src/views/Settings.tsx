import { Check, ChevronRight, Folder as FolderIcon, FolderInput, FolderPlus, HardDrive, MoreHorizontal, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DialogFooter } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api, ApiError } from "../api";
import { Ask, Dialog, NameAlbum } from "../Dialog";
import { lang, t } from "../i18n";
import { isInsideOrSame, moveVerdict, subpathOf, type FolderCheck } from "../lib/folders";
import { go, useAsync } from "../lib/hooks";
import { size } from "../lib/size";
import { LOOKS, PALETTES, type Look, type Palette, type Theme } from "../lib/theme";
import { LOOK_SPECS } from "../looks";
import type { Folder, Library, Scan, UpdateCheck } from "../types";
import { AdjustElsewhere, Care, Clock, Connections, Vision, VisionAdvanced } from "./More";
import { ScanChanges } from "./ScanChanges";
import { FamilyAndSharesSection } from "./Sharing";
import { SmallVideosSection } from "./SmallVideos";

declare global { interface Window { pinejayDesktop?: { chooseFolder(): Promise<string | null>; openLogs?(): Promise<void> } } }

export function SwitchRow({ id, checked, disabled, onChange, title, children }: { id: string; checked: boolean; disabled?: boolean; onChange(v: boolean): void; title: string; children?: ReactNode }) {
  return <label htmlFor={id} className="switch-row min-h-10 py-0.5 cursor-pointer has-[button:disabled]:cursor-default">
    <Switch id={id} className="mt-0.5" checked={checked} disabled={disabled} onCheckedChange={onChange} />
    <span className="grid gap-0.5 min-w-0 flex-1">
      <span className="text-[15px] font-medium leading-snug text-foreground">{title}</span>
      {children}
    </span>
  </label>;
}

function folderError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "folder_overlaps") return t.folderOverlaps(String(e.details.name || e.details.path || ""));
    if (e.code === "folder_contains_data") return t.folderContainsData;
    if (e.code === "folder_not_found") return t.folderNotFound;
    if (e.code === "folder_not_writable") return t.folderNotWritable;
  }
  return (e as Error).message;
}

export function useAddFolder(done: () => void) {
  const [browsing, browse] = useState(false), [error, fail] = useState("");
  const add = async (path: string) => { try { await api.addFolder(path); fail(""); browse(false); done(); } catch (e) { fail(folderError(e)); } };
  const start = async () => {
    fail("");
    if (!window.pinejayDesktop) { browse(true); return; }
    const path = await window.pinejayDesktop.chooseFolder();
    if (path) await add(path);
  };
  return { start, error, dialog: browsing ? <Browse onChoose={add} onClose={() => browse(false)} error={error} /> : null };
}

/** 从手机传来的照片放在哪。选的文件夹不在库里就顺带加进来；不能写就不加，保持原样。 */
function Inbox({ folders, current, onDone }: { folders: Folder[]; current: number | null; onDone(): void }) {
  const [browsing, browse] = useState(false), [error, fail] = useState(""), [busy, work] = useState(false);
  const button = useRef<HTMLButtonElement>(null), folder = folders.find(f => f.id === current);
  const save = async (id: number | null) => { await api.saveSettings({ inbox_folder_id: id }); onDone(); };
  const choose = async (path: string) => {
    work(true); fail("");
    try {
      const known = folders.find(f => f.path === path), { id } = known ?? await api.addFolder(path);
      try { await save(id); } catch (e) { if (!known) await api.removeFolder(id).catch(() => {}); throw e; }
      browse(false);
    } catch (e) { fail(folderError(e)); } finally { work(false); }
  };
  const start = async () => {
    fail("");
    if (!window.pinejayDesktop) { browse(true); return; }
    const path = await window.pinejayDesktop.chooseFolder();
    if (path) await choose(path);
  };
  return <div className="form grid gap-1.5"><Label>{t.inbox}</Label><p className="soft small">{t.inboxHint}{window.pinejayDesktop && ` ${t.inboxDesktop}`}</p>
    {folder && <p className="path">{folder.path}</p>}
    <div className="flex flex-wrap gap-2"><Button ref={button} variant="secondary" disabled={busy} onClick={() => void start()}><FolderInput className="size-4" />{folder ? t.inboxChange : t.inboxChoose}</Button>
      {folder && <Button variant="secondary" disabled={busy} onClick={() => void save(null).catch((e: Error) => fail(e.message))}>{t.inboxOff}</Button>}</div>
    {!browsing && <ErrorMsg>{error}</ErrorMsg>}
    {browsing && <Browse title={t.inboxTitle} initialPath={folder?.path} busy={busy} error={error} onChoose={p => void choose(p)} onClose={() => { browse(false); fail(""); }} returnFocus={button.current} />}
  </div>;
}

export function Browse({ title = t.addFolder, initialPath, startAtParent = false, root, onChoose, onClose, error, chooseLabel = t.chooseHere, busy = false, returnFocus }: {
  title?: string; initialPath?: string; startAtParent?: boolean; root?: string; onChoose(path: string): void; onClose(): void; error: string; chooseLabel?: string; busy?: boolean; returnFocus?: HTMLElement | null;
}) {
  const [picked, setPicked] = useState<string | undefined>();
  const [fallbackHome, setFallbackHome] = useState(false);
  const target = fallbackHome ? undefined : picked ?? initialPath;
  const useParent = !fallbackHome && picked === undefined && startAtParent && !!initialPath;
  const { data, error: failed } = useAsync(() => api.browse(target, useParent), [target, useParent]);
  // 换位置时若连上级都打不开，退回默认位置浏览
  useEffect(() => { if (failed && !root && target !== undefined) setFallbackHome(true); }, [failed, root, target]);
  const goDir = (next: string) => { setFallbackHome(false); setPicked(next); };
  const canUp = !!data?.parent && (!root || isInsideOrSame(root, data.parent));
  const canChoose = !!data && !busy && (!root || subpathOf(root, data.path) !== null);
  return <Dialog title={title} onClose={onClose} wide returnFocus={returnFocus}>
    <p className="path here-path">{data?.path ?? target}</p>
    <ul className="browse">{canUp && <li><Button variant="ghost" className="w-full min-w-0 justify-start gap-2.5 min-h-[42px] px-3 font-normal" onClick={() => goDir(data!.parent!)}><FolderIcon className="size-[18px] shrink-0 text-primary" />{t.up}</Button></li>}
      {data?.folders.map(f => <li key={f.path}><Button variant="ghost" className="w-full min-w-0 justify-start gap-2.5 min-h-[42px] px-3 font-normal" title={f.name} onClick={() => goDir(f.path)}><FolderIcon className="size-[18px] shrink-0 text-primary" /><span className="min-w-0 flex-1 truncate text-left">{f.name}</span></Button></li>)}
      {data && !data.folders.length && <li className="soft px-3 py-2.5">{t.noSubfolders}</li>}</ul>
    <ErrorMsg>{error || (failed && (root || target === undefined) ? folderError(failed) : "")}</ErrorMsg>
    <DialogFooter className="mt-4"><Button variant="secondary" onClick={onClose}>{t.cancel}</Button><Button disabled={!canChoose} onClick={() => onChoose(data!.path)}>{busy ? t.moveChecking : chooseLabel}</Button></DialogFooter>
  </Dialog>;
}

function MoveFolder({ folder, onDone, onClose, returnFocus }: { folder: Folder; onDone(): void; onClose(): void; returnFocus?: HTMLElement | null }) {
  const [checked, setChecked] = useState<{ path: string; result: FolderCheck } | null>(null);
  const [checking, setChecking] = useState(false), [saving, setSaving] = useState(false);
  const [forced, setForced] = useState(false), [error, fail] = useState("");
  const desktop = !!window.pinejayDesktop;

  const verify = async (path: string) => {
    setChecking(true); fail("");
    try {
      const result = await api.checkFolder(folder.id, path);
      setChecked({ path, result }); setForced(false);
    } catch (e) { fail(folderError(e)); } finally { setChecking(false); }
  };
  const pickDesktop = async () => {
    setChecked(null); setForced(false); fail("");
    const path = await window.pinejayDesktop?.chooseFolder();
    if (!path) { onClose(); return; }
    await verify(path);
  };
  useEffect(() => { if (desktop) void pickDesktop(); }, []);

  const repick = () => {
    if (desktop) { void pickDesktop(); return; }
    setChecked(null); setForced(false); fail("");
  };
  const apply = async () => {
    if (!checked) return;
    setSaving(true); fail("");
    try {
      await api.editFolder(folder.id, { path: checked.path });
      onDone(); onClose();
    } catch (e) { fail(folderError(e)); } finally { setSaving(false); }
  };

  if (checked) {
    const verdict = moveVerdict(checked.result);
    return <Dialog title={t.moveFolder} onClose={onClose} wide returnFocus={returnFocus}>
      <p className="path here-path">{checked.path}</p>
      {verdict === "all" && <p className="mt-3">{t.moveAllMatched(checked.result.checked)}</p>}
      {verdict === "empty" && <p className="mt-3">{t.moveEmpty}</p>}
      {verdict === "partial" && <>
        <p className="mt-3">{t.movePartial(checked.result.found, checked.result.checked)}</p>
        <ul className="missing-list">{checked.result.missing.map(m => <li key={m} className="path">{m}</li>)}</ul>
        <p className="soft small mt-2">{t.movePartialHint}</p>
      </>}
      {verdict === "none" && <>
        <p className="mt-3 note">{t.moveNone(checked.result.checked)}</p>
        {!!checked.result.missing.length && <ul className="missing-list">{checked.result.missing.map(m => <li key={m} className="path">{m}</li>)}</ul>}
        <label htmlFor="move-force" className="flex items-start gap-2.5 mt-3 text-sm cursor-pointer">
          <Checkbox id="move-force" className="mt-0.5" checked={forced} onCheckedChange={v => setForced(v === true)} />
          <span>{t.moveForceCheck}</span>
        </label>
      </>}
      <ErrorMsg>{error}</ErrorMsg>
      <DialogFooter className="mt-5">
        {verdict === "none" ? <>
          <Button variant="secondary" onClick={onClose}>{t.cancel}</Button>
          <Button variant={forced ? "secondary" : "default"} autoFocus onClick={repick}>{t.moveRepick}</Button>
          {forced && <Button variant="destructive" disabled={saving} onClick={() => void apply()}>{t.moveContinue}</Button>}
        </> : <>
          <Button variant="secondary" onClick={repick}>{t.moveRepick}</Button>
          <Button disabled={saving} onClick={() => void apply()}>{verdict === "partial" ? t.moveContinue : t.moveConfirm}</Button>
        </>}
      </DialogFooter>
    </Dialog>;
  }
  if (desktop) {
    if (!error && !checking) return null;
    return <Dialog title={t.moveFolder} onClose={onClose} returnFocus={returnFocus}>
      {checking ? <p className="soft">{t.moveChecking}</p> : <ErrorMsg>{error}</ErrorMsg>}
      <DialogFooter className="mt-4"><Button variant="secondary" onClick={onClose}>{t.cancel}</Button><Button disabled={checking} onClick={() => void pickDesktop()}>{t.moveRepick}</Button></DialogFooter>
    </Dialog>;
  }
  return <Browse title={t.moveFolderChoose} initialPath={folder.path} startAtParent onChoose={p => void verify(p)} onClose={onClose} error={error} busy={checking} returnFocus={returnFocus} />;
}

function ExcludeDialog({ folder, onDone, onClose, returnFocus }: { folder: Folder; onDone(): void; onClose(): void; returnFocus?: HTMLElement | null }) {
  const [picking, setPicking] = useState(false), [error, fail] = useState("");
  const save = async (next: string[]) => {
    try { await api.editFolder(folder.id, { exclude: next }); fail(""); setPicking(false); onDone(); } catch (e) { fail(folderError(e)); }
  };
  // 交由服务端解析真实路径再算相对路径，兼容软链接与 Windows 映射网络盘
  const choose = async (path: string) => {
    try { await api.addExclude(folder.id, path); fail(""); setPicking(false); onDone(); } catch (e) { fail(folderError(e)); }
  };
  const add = async () => {
    fail("");
    if (!window.pinejayDesktop) { setPicking(true); return; }
    const path = await window.pinejayDesktop.chooseFolder();
    if (path) await choose(path);
  };
  const excludeList = folder.exclude ?? [];
  if (picking) return <Browse title={t.excludeChoose} initialPath={folder.path} root={folder.path} chooseLabel={t.excludeHere} onChoose={p => void choose(p)} onClose={() => { setPicking(false); fail(""); }} error={error} returnFocus={returnFocus} />;
  return <Dialog title={t.excludeSubfolders} onClose={onClose} wide returnFocus={returnFocus}>
    <p className="soft">{t.excludeHint}</p>
    {excludeList.length ? <ul className="lines">
      {excludeList.map(rel => <li key={rel}><div className="grow"><span className="path">{rel}</span></div><Button variant="secondary" size="sm" onClick={() => void save(excludeList.filter(x => x !== rel))}>{t.restoreInclude}</Button></li>)}
    </ul> : <p className="soft small mt-3">{t.excludeEmpty}</p>}
    <ErrorMsg>{error}</ErrorMsg>
    <DialogFooter className="mt-5"><Button variant="secondary" onClick={() => void add()}><FolderPlus className="size-4" />{t.excludeAdd}</Button><Button onClick={onClose}>{t.done}</Button></DialogFooter>
  </Dialog>;
}

export function Welcome({ onDone }: { onDone(): void }) {
  const { start, error, dialog } = useAddFolder(onDone);
  return <div className="welcome outline-none" tabIndex={-1}><img src="/icon-256.png" width={112} height={112} alt="" /><h1>{t.welcome}</h1><p>{t.welcomeHint}</p>
    <Button size="lg" className="mt-3 h-12 rounded-xl px-6 text-[16px]" onClick={() => void start()}><FolderPlus className="size-5" />{t.addFolder}</Button>{!dialog && <ErrorMsg>{error}</ErrorMsg>}{dialog}</div>;
}

export function SignIn({ onDone }: { onDone(): void }) {
  const [password, set] = useState(""), [error, fail] = useState(""), [busy, work] = useState(false);
  const submit = async () => {
    work(true);
    try { await api.signIn(password); onDone(); } catch (e) {
      const a = e as ApiError;
      fail(a.code === "too_many_attempts" ? t.tooMany(Number(a.details.retry_after ?? 30)) : a.code === "wrong_password" ? t.wrongPassword : a.message);
    } finally { work(false); }
  };
  return <form className="welcome" onSubmit={e => { e.preventDefault(); void submit(); }}><img src="/icon-256.png" width={96} height={96} alt="" /><h1>RawLab Photos</h1>
    <Input className="w-[280px] h-[46px]" type="password" autoComplete="current-password" aria-label={t.password} placeholder={t.password} value={password} onChange={e => set(e.target.value)} autoFocus required />
    <Button size="lg" className="mt-3 h-12 rounded-xl px-6 text-[16px]" disabled={busy}>{t.signIn}</Button><ErrorMsg>{error}</ErrorMsg></form>;
}

const SETTINGS_SECTIONS = [
  ["set-folders", () => t.folders],
  ["set-small", () => t.smallTitle],
  ["set-family", (mode: string) => mode === "password" ? t.familyAndShares : t.shareListTitle],
  ["set-smart", () => t.smart],
  ["set-clock", () => t.clock],
  ["set-similar", () => t.tocSimilar],
  ["set-look", () => t.lookAndFeel],
  ["set-backup", () => t.backup],
  ["set-keys", () => t.keysTitle],
  ["set-about", () => t.aboutTitle],
] as const;

export function Settings({ look, setLook, theme, setTheme, palette, setPalette, mode, library, changed, scan }: { look: Look; setLook(v: Look): void; theme: Theme; setTheme(v: Theme): void; palette: Palette; setPalette(v: Palette): void; mode: string; library?: Library; changed(): void; scan: Scan | null }) {
  const { data: folders, reload } = useAsync(api.folders, []);
  const { data: settings, reload: reread } = useAsync(api.settings, []);
  const [removing, remove] = useState<Folder | null>(null), [moving, setMoving] = useState<Folder | null>(null), [renaming, setRenaming] = useState<Folder | null>(null), [excludingId, setExcludingId] = useState<number | null>(null);
  const [dialogReturn, setDialogReturn] = useState<HTMLElement | null>(null);
  const menuBtns = useRef<Record<number, HTMLButtonElement | null>>({});
  const [error, fail] = useState(""), [advError, failAdv] = useState(""), scanning = !!scan?.running;
  const [activeSection, setActiveSection] = useState<string>("set-folders");
  const pageRef = useRef<HTMLDivElement>(null), lookSecRef = useRef<HTMLElement>(null), keepLookY = useRef<number | null>(null), lockTocUntil = useRef(0), pendingHash = useRef(location.hash.slice(1));
  const again = () => { reload(); changed(); };
  const excluding = folders?.find(f => f.id === excludingId) ?? null;
  const runAdv = async (job: Promise<unknown>) => { try { await job; failAdv(""); again(); } catch (e) { failAdv((e as Error).message); } };
  const switchLook = (next: Look) => {
    if (next === look) return;
    if (lookSecRef.current) keepLookY.current = lookSecRef.current.getBoundingClientRect().top;
    setLook(next);
  };
  // 切换主题后两套设置页总高不同，把“外观”一节钉在屏幕原位
  useLayoutEffect(() => {
    if (keepLookY.current === null) return;
    const want = keepLookY.current;
    keepLookY.current = null;
    const sec = lookSecRef.current, sc = pageRef.current?.closest<HTMLElement>("[data-scroll]");
    if (!sec || !sc) return;
    const delta = sec.getBoundingClientRect().top - want;
    if (Math.abs(delta) > 0.5) sc.scrollTop += delta;
  }, [look]);
  const { start, error: addError, dialog } = useAddFolder(again);
  const run = async (job: Promise<unknown>) => { try { await job; fail(""); again(); } catch (e) { fail((e as Error).message); } };
  const lastFinishedAt = scan?.last_finished?.at ?? "";
  useEffect(() => { reload(); }, [scanning, lastFinishedAt, reload]);

  useEffect(() => {
    const sc = pageRef.current?.closest<HTMLElement>("[data-scroll]");
    if (!sc) return;
    let frame = 0;
    const update = () => {
      if (Date.now() < lockTocUntil.current) return;
      const top = sc.getBoundingClientRect().top;
      if (sc.scrollHeight - sc.scrollTop - sc.clientHeight < 24) {
        setActiveSection(SETTINGS_SECTIONS.at(-1)![0]);
        return;
      }
      let current: string = SETTINGS_SECTIONS[0][0];
      for (const [id] of SETTINGS_SECTIONS) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top - top <= 88) current = id;
      }
      setActiveSection(current);
    };
    const onScroll = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(update); };
    update();
    sc.addEventListener("scroll", onScroll, { passive: true });
    return () => { sc.removeEventListener("scroll", onScroll); cancelAnimationFrame(frame); };
  }, []);

  const jumpSection = (id: string) => {
    const el = document.getElementById(id);
    if (!el) return;
    lockTocUntil.current = Date.now() + 400;
    setActiveSection(id);
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
  };

  // 从外部跳到 /settings#set-xxx 时滚到对应一节；文件夹与设置加载撑高页面后再对齐一次，用户手动滚动则取消
  useEffect(() => {
    if (!pendingHash.current) return;
    const cancel = () => { pendingHash.current = ""; };
    for (const ev of ["wheel", "touchstart", "pointerdown"] as const) window.addEventListener(ev, cancel, { capture: true, passive: true, once: true });
    return () => { for (const ev of ["wheel", "touchstart", "pointerdown"] as const) window.removeEventListener(ev, cancel, { capture: true }); };
  }, []);

  useEffect(() => {
    const id = pendingHash.current;
    if (!id) return;
    const el = document.getElementById(id);
    if (!el) { pendingHash.current = ""; return; }
    lockTocUntil.current = Date.now() + 400;
    setActiveSection(id);
    el.scrollIntoView({ behavior: "auto", block: "start" });
    if (folders !== undefined && settings !== undefined) pendingHash.current = "";
  }, [folders, settings]);

  const seen = scan?.progress.embed, sem = library?.features.semantic_search, got = scan?.insight.semantic_download, device = scan?.insight.semantic_device, auto = library?.features.auto_adjust, faces = library?.features.people;
  return <div ref={pageRef} className="page settings-page"><header className="title"><h1>{t.settings}</h1></header>
    <div className="settings-layout">
      <nav className="settings-toc" aria-label={t.tocNav}>
        {SETTINGS_SECTIONS.map(([id, label]) => (
          <button key={id} type="button" aria-current={activeSection === id ? "true" : undefined} onClick={() => jumpSection(id)}>{label(mode)}</button>
        ))}
      </nav>
      <div className="settings-body">
        <section id="set-folders" className="set"><h2>{t.folders}</h2><div className="set-body"><p className="soft">{t.foldersHint}</p>
          <ul className="folders">{folders?.map(f => <li key={f.id}><HardDrive size={20} /><div className="grow"><div className="flex flex-wrap items-center gap-2"><b>{f.name || f.path}</b>{f.family_hidden && <Badge variant="secondary" className="font-normal">{t.hiddenFromFamily}</Badge>}</div>{f.path && <span className="soft path">{f.path}</span>}
            <span className={`soft st num ${f.status}`}>{t[`st_${f.status}`]}{f.status !== "pending" && `${lang === "en" ? ", " : "，"}${t.count(f.photos)}`}</span>{f.message && <span className="note">{f.message}</span>}
            {f.status === "suspicious" && <Button variant="link" className="h-auto p-0 font-normal" onClick={() => void run(api.startScan([f.id]))}>{t.acceptMissing}</Button>}
            {f.status === "offline" && <div className="mt-1.5"><Button variant="secondary" size="sm" onClick={e => { setDialogReturn(e.currentTarget); setMoving(f); }}>{t.moveFolder}</Button></div>}
            {mode === "password" && <label htmlFor={`folder-hide-${f.id}`} className="inline-flex items-center gap-2 mt-2 text-sm cursor-pointer">
              <Switch id={`folder-hide-${f.id}`} checked={!!f.family_hidden} onCheckedChange={v => void run(api.editFolder(f.id, { family_hidden: v }))} />
              <span>{t.hideFromFamily}</span>
            </label>}
            {!!f.exclude?.length && <div className="excluded-tags"><span className="soft small">{t.excludedLabel}</span>
              {f.exclude.map(rel => <span key={rel} className="excluded-chip"><span className="path">{rel}</span><button type="button" aria-label={t.removeExclude(rel)} title={t.restoreInclude} onClick={() => void run(api.editFolder(f.id, { exclude: (f.exclude ?? []).filter(x => x !== rel) }))}><X className="size-3.5" aria-hidden="true" /></button></span>)}
            </div>}</div>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button ref={el => { menuBtns.current[f.id] = el; }} variant="ghost" size="icon" className="self-start size-9 shrink-0" aria-label={t.folderActions(f.name || f.path || "")} title={t.moreActions}>
                  <MoreHorizontal className="size-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => { setDialogReturn(menuBtns.current[f.id] ?? null); setMoving(f); }}>{t.moveFolder}</DropdownMenuItem>
                <DropdownMenuItem onSelect={() => { setDialogReturn(menuBtns.current[f.id] ?? null); setRenaming(f); }}>{t.rename}</DropdownMenuItem>
                <DropdownMenuItem onSelect={() => { setDialogReturn(menuBtns.current[f.id] ?? null); setExcludingId(f.id); }}>{t.excludeSubfolders}</DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem variant="destructive" onSelect={() => { setDialogReturn(menuBtns.current[f.id] ?? null); remove(f); }}>{t.removeFolder}</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu></li>)}</ul>
          <div className="acts"><Button onClick={() => void start()}><FolderPlus className="size-4" />{t.addFolder}</Button><Button variant="secondary" disabled={scanning || !folders?.length} onClick={() => void run(api.startScan())}>{t.scanNow}</Button><Button variant="secondary" onClick={() => go("/compare")}>{t.compareTitle}</Button></div>
          <ScanChanges refreshKey={`${lastFinishedAt}:${scan?.video?.running ? 1 : 0}`} />
          <div className="form"><div className="grid gap-1.5"><Label htmlFor="scan-every">{t.scanEvery}</Label>
            <Select disabled={!settings} value={String(settings?.scan_interval_minutes ?? 30)} onValueChange={v => void run(api.saveSettings({ scan_interval_minutes: +v }).then(reread))}>
              <SelectTrigger id="scan-every" className="w-full"><SelectValue /></SelectTrigger>
              <SelectContent>
                {settings && ![0, 30, 360, 1440].includes(settings.scan_interval_minutes) && <SelectItem value={String(settings.scan_interval_minutes)}>{t.everyOther(settings.scan_interval_minutes)}</SelectItem>}
                {([30, 360, 1440, 0] as const).map(n => <SelectItem key={n} value={String(n)}>{t[`every_${n}`]}</SelectItem>)}
              </SelectContent>
            </Select></div></div>
          {settings && folders && <Inbox folders={folders} current={settings.inbox_folder_id} onDone={() => { reread(); again(); }} />}
          {scan?.disk_low
            ? <p className="note" role="status">{t.diskLowTitle}{lang === "en" ? ". " : "，"}{t.diskLowHint}</p>
            : scan?.insight.preview_problem && <p className="note">{lang === "zh" ? scan.insight.preview_problem : t.previewMigratePaused}</p>}
          <ErrorMsg>{error || (!dialog ? addError : "")}</ErrorMsg></div></section>
        <Separator />
        <SmallVideosSection />
        <Separator />
        <FamilyAndSharesSection mode={mode} inbox={folders?.find(f => f.id === settings?.inbox_folder_id)} />
        <Separator />
        <section id="set-smart" className="set"><h2>{t.smart}</h2><div className="set-body"><p className="soft">{t.smartHint}</p>
          <SwitchRow id="sw-semantic" checked={!!settings?.semantic_enabled} disabled={!settings || sem === "not_installed"} onChange={v => void run(api.saveSettings({ semantic_enabled: v }).then(reread))} title={t.semantic}>
            <span className="soft small">{sem === "not_installed" ? t.semanticMissing : t.semanticHint}</span>
            {(sem === "ready" || sem === "preparing") && <>
              <span className="soft small num">{got ? `${t.working_download} ${size(got.done)} / ${size(got.total)}` : sem === "preparing" ? t.semanticPreparing : seen && (seen.done ?? 0) < (seen.total ?? 0) ? t.seenOf(seen.done ?? 0, seen.total ?? 0) : ""}</span>
              {device && device.reason !== "no_gpu_support" && <span className="soft small">{t.semanticOn[device.reason ?? "gpu"]}</span>}
              {scan?.insight.semantic_problem && <span className="note">{scan.insight.semantic_problem}</span>}
            </>}
          </SwitchRow>
          <SwitchRow id="sw-people" checked={!!settings?.people_enabled && faces !== "not_installed"} disabled={!settings || !faces || faces === "not_installed"} onChange={v => void run(api.saveSettings({ people_enabled: v }).then(reread))} title={t.peopleOnLabel}>
            <span className="soft small">{faces === "not_installed" ? t.semanticMissing : faces === "off" ? t.peopleIntroHint : t.peopleOnHint}</span>
          </SwitchRow>
          <SwitchRow id="sw-adjust" checked={!!settings?.auto_adjust && auto !== "not_installed"} disabled={!settings || !auto || auto === "not_installed"} onChange={v => void run(api.saveSettings({ auto_adjust: v }).then(reread))} title={t.autoAdjustOn}>
            <span className="soft small">{auto === "not_installed" ? t.autoAdjustMissing : t.autoAdjustHint}</span>
          </SwitchRow>
          <AdjustElsewhere {...{ settings, reread, changed, scan }} />
          <Vision {...{ settings, reread, changed, library, scan }} />
          <SwitchRow id="sw-pause" checked={!!settings?.analysis_paused} disabled={!settings} onChange={v => void run(api.saveSettings({ analysis_paused: v }).then(reread))} title={t.pause}>
            <span className="soft small">{t.pauseHint}</span>
          </SwitchRow>
          <details id="set-advanced" className="advanced">
            <summary className="advanced-sum"><ChevronRight className="size-4 shrink-0 advanced-arrow" aria-hidden="true" /><span>{t.advancedSummary}</span></summary>
            <div className="advanced-body">
              {sem !== "not_installed" && <div className="form mt-0"><div className="grid gap-1.5"><Label htmlFor="semantic-model">{t.semanticModel}</Label>
                <Select disabled={!settings} value={settings?.semantic_model ?? "standard"} onValueChange={v => void runAdv(api.saveSettings({ semantic_model: v }).then(reread))}>
                  <SelectTrigger id="semantic-model" className="w-full"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {(["standard", "accurate"] as const).map(m => <SelectItem key={m} value={m}>{t[`model_${m}`]}</SelectItem>)}
                  </SelectContent>
                </Select>
                <span className="soft small">{t.semanticModelHint}</span><ErrorMsg>{advError}</ErrorMsg></div></div>}
              <VisionAdvanced {...{ settings, reread, changed }} />
            </div>
          </details>
          <Connections /></div></section>
        <Separator />
        <Clock {...{ settings, reread, changed }} />
        <Separator />
        <section id="set-similar" className="set"><h2>{t.similar}</h2><div className="set-body">
          <SwitchRow id="sw-similar" checked={!!settings?.group_similar} disabled={!settings} onChange={v => void run(api.saveSettings({ group_similar: v }).then(reread))} title={t.similarOn}>
            <span className="soft small">{t.similarHint}</span>
          </SwitchRow>
          <SwitchRow id="sw-tuck" checked={settings ? settings.tuck_screenshots : true} disabled={!settings} onChange={v => void run(api.saveSettings({ tuck_screenshots: v }).then(() => { reread(); changed(); }))} title={t.tuckOn}>
            <span className="soft small">{t.tuckHint}</span>
          </SwitchRow>
          {!!library?.copies && <p className="soft after">{t.copiesAre(library.copies)} <Button variant="link" className="h-auto p-0 font-normal" onClick={() => go("/copies")}>{t.copiesSee}</Button></p>}</div></section>
        <Separator />
        <section id="set-look" ref={lookSecRef} className="set"><h2>{t.lookAndFeel}</h2><div className="set-body">
          <div className="looks" role="group" aria-label={t.look}>
            {LOOKS.map(id => (
              <button key={id} type="button" className="look-card" aria-pressed={look === id} onClick={() => switchLook(id)}>
                <LookPreview id={id} palette={palette} />
                <span className="look-foot">
                  <span className="look-name">{t[`look_${id}`]}</span>
                  <span className="look-check" aria-hidden="true"><Check size={12} strokeWidth={3} /></span>
                </span>
              </button>
            ))}
          </div>
          <ToggleGroup type="single" variant="segmented" value={theme} onValueChange={v => { if (v) setTheme(v as Theme); }} aria-label={t.lookAndFeel} className="mt-4">
            {(["auto", "light", "dark"] as const).map(v => <ToggleGroupItem key={v} value={v}>{t[`theme_${v}`]}</ToggleGroupItem>)}
          </ToggleGroup>
          {LOOK_SPECS[look].hasPalettes && <div className="palettes" role="group" aria-label={t.palette}>
            {PALETTES.map(id => (
              <Button
                key={id}
                type="button"
                variant="outline"
                size="sm"
                data-palette={id}
                aria-pressed={palette === id}
                className="h-9 gap-2 rounded-lg border-border bg-background pl-2.5 pr-3 font-normal text-foreground shadow-none hover:bg-secondary hover:text-foreground dark:bg-background dark:hover:bg-secondary aria-pressed:border-primary aria-pressed:bg-accent aria-pressed:text-accent-foreground aria-pressed:font-medium aria-pressed:hover:bg-accent aria-pressed:hover:text-accent-foreground"
                onClick={() => setPalette(id)}
              >
                <span className="size-4 shrink-0 rounded-full swatch-dot" aria-hidden="true" />
                <span>{t[`palette_${id}`]}</span>
              </Button>
            ))}
          </div>}
        </div></section>
        <Care {...{ scan, changed }} />
        <Separator />
        <section id="set-keys" className="set"><h2>{t.keysTitle}</h2><div className="set-body"><p className="soft">{t.keysHint}</p>
          <div className="acts"><Button variant="secondary" onClick={() => dispatchEvent(new Event("show-shortcuts"))}>{t.keysShow}</Button></div></div></section>
        <Separator />
        <AboutSection version={library?.version} />
        {mode === "password" && <><Separator /><section className="set"><span className="set-spacer" aria-hidden="true" /><div className="set-body"><Button variant="secondary" onClick={() => void api.signOut().finally(() => location.assign("/"))}>{t.signOut}</Button></div></section></>}
      </div>
    </div>
    {dialog}
    {moving && <MoveFolder folder={moving} onDone={again} onClose={() => setMoving(null)} returnFocus={dialogReturn} />}
    {renaming && <NameAlbum title={t.renameFolder} value={renaming.name || renaming.path || ""} label={t.folderName} yes={t.save} onNo={() => setRenaming(null)} onYes={name => { setRenaming(null); void run(api.editFolder(renaming.id, { name })); }} returnFocus={dialogReturn} />}
    {excluding && <ExcludeDialog folder={excluding} onDone={again} onClose={() => setExcludingId(null)} returnFocus={dialogReturn} />}
    {removing && <Ask title={t.removeFolder} text={t.removeFolderAsk(removing.name || removing.path || "")} yes={t.removeFolder} onNo={() => remove(null)} onYes={() => { void run(api.removeFolder(removing.id)); remove(null); }} returnFocus={dialogReturn} />}
  </div>;
}

const REPO_URL = "https://github.com/dancancer/rawlab-photos";
const RELEASES_PAGE = `${REPO_URL}/releases`;

function AboutSection({ version }: { version?: string }) {
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<UpdateCheck | null>(null);
  const [failed, setFailed] = useState(false);
  const openLogs = window.pinejayDesktop?.openLogs;

  const check = async () => {
    setChecking(true);
    setFailed(false);
    setResult(null);
    try {
      setResult(await api.checkUpdates());
    } catch {
      setFailed(true);
    } finally {
      setChecking(false);
    }
  };

  const downloadUrl = result?.url?.startsWith(`${RELEASES_PAGE}/`) ? result.url : null;
  return <section id="set-about" className="set"><h2>{t.aboutTitle}</h2><div className="set-body">
    <p className="font-medium text-foreground">RawLab Photos{version && <span className="soft num font-normal ml-2">{version}</span>}</p>
    <div className="acts items-center">
      <Button variant="secondary" disabled={checking} onClick={() => void check()}>{checking ? t.updateChecking : t.updateCheck}</Button>
      {result?.status === "up_to_date" && <span className="soft text-sm" role="status">{t.updateLatest}</span>}
      {result?.status === "no_releases" && <span className="soft text-sm" role="status">{t.updateNone}</span>}
      {result?.status === "update_available" && result.latest && (
        <span className="text-sm inline-flex flex-wrap items-center gap-x-2 gap-y-1" role="status">
          <span>{t.updateAvailable(result.latest)}</span>
          {downloadUrl && <Button asChild variant="link" className="h-auto p-0 text-sm font-normal"><a href={downloadUrl} target="_blank" rel="noopener noreferrer">{t.updateDownload}</a></Button>}
        </span>
      )}
      {failed && (
        <ErrorMsg className="mt-0">
          {t.updateFailed}{" "}
          <Button asChild variant="link" className="h-auto p-0 text-[13px] font-normal align-baseline"><a href={RELEASES_PAGE} target="_blank" rel="noopener noreferrer">{t.updateReleases}</a></Button>
        </ErrorMsg>
      )}
    </div>
    {openLogs && <div className="acts"><Button variant="secondary" onClick={() => void openLogs().catch(() => {})}>{t.aboutOpenLogs}</Button></div>}
    <p className="soft small mt-4">
      <Button asChild variant="link" className="h-auto p-0 text-[13px] font-normal">
        <a href={REPO_URL} target="_blank" rel="noopener noreferrer">{t.aboutSource}</a>
      </Button>
    </p>
  </div></section>;
}

/** 用各主题自己的变量画小示意图，跟着当前深浅和配色自动变化，不触发另一套数字字体下载。 */
function LookPreview({ id, palette }: { id: Look; palette: Palette }) {
  if (id === "wing") {
    return (
      <span className="look-shot look-shot-wing" data-look="wing" aria-hidden="true">
        <span className="lp-side">
          <span className="lp-brand" />
          <span className="lp-nav on"><span className="lp-dot" /><span className="lp-bar" /></span>
          <span className="lp-nav"><span className="lp-bar" /></span>
          <span className="lp-nav"><span className="lp-bar short" /></span>
        </span>
        <span className="lp-main">
          <span className="lp-top"><span className="lp-search" /></span>
          <span className="lp-sheet">
            <span className="lp-year-bar" />
            <span className="lp-row">
              <span className="lp-ph w3" /><span className="lp-ph w2" /><span className="lp-ph w2" />
            </span>
            <span className="lp-row">
              <span className="lp-ph w2" /><span className="lp-ph w2" /><span className="lp-ph w3" />
            </span>
          </span>
        </span>
        <span className="lp-years">
          {[0, 1, 2, 3, 4, 5, 6].map(n => <span key={n} className={n === 1 ? "lp-y on" : "lp-y"} />)}
        </span>
      </span>
    );
  }
  if (id === "tabs") {
    return (
      <span className="look-shot look-shot-tabs" data-look="tabs" data-palette={palette} aria-hidden="true">
        <span className="lp-side">
          <span className="lp-brand" />
          <span className="lp-nav on" data-hue="3"><span className="lp-dot" /><span className="lp-bar" /></span>
          <span className="lp-nav"><span className="lp-bar" /></span>
          <span className="lp-nav"><span className="lp-bar short" /></span>
        </span>
        <span className="lp-main" data-hue="3">
          <span className="lp-top"><span className="lp-search" /></span>
          <span className="lp-sheet">
            <span className="lp-day-line"><span className="lp-title-bar" /><span className="lp-pill" data-hue="3" /></span>
            <span className="lp-row">
              <span className="lp-ph w2" /><span className="lp-ph w3" /><span className="lp-ph w2" />
            </span>
            <span className="lp-row">
              <span className="lp-ph w3" /><span className="lp-ph w2" /><span className="lp-ph w2" />
            </span>
          </span>
        </span>
        <span className="lp-board">
          <span className="lp-tab on" data-hue="3" />
          <span className="lp-tab" data-hue="0" />
          <span className="lp-tab" data-hue="2" />
          <span className="lp-tab" data-hue="5" />
        </span>
      </span>
    );
  }
  return (
    <span className="look-shot look-shot-cal" data-look="calendar" data-palette={palette} aria-hidden="true">
      <span className="lp-side">
        <span className="lp-brand" />
        <span className="lp-nav on"><span className="lp-bar" /></span>
        <span className="lp-nav"><span className="lp-bar" /></span>
        <span className="lp-nav"><span className="lp-bar short" /></span>
      </span>
      <span className="lp-main">
        <span className="lp-top"><span className="lp-search" /></span>
        <span className="lp-cal-body">
          <span className="lp-cal-group">
            <span className="lp-cal-col">
              <span className="lp-cal-num">28</span>
              <span className="lp-cal-sub" />
              <span className="lp-cal-sub short" />
            </span>
            <span className="lp-cal-grid">
              <span className="lp-row"><span className="lp-ph w3" /><span className="lp-ph w2" /></span>
              <span className="lp-row"><span className="lp-ph w2" /><span className="lp-ph w3" /></span>
            </span>
          </span>
          <span className="lp-cal-group">
            <span className="lp-cal-col">
              <span className="lp-cal-num sun">27</span>
              <span className="lp-cal-sub short" />
            </span>
            <span className="lp-cal-grid">
              <span className="lp-row"><span className="lp-ph w2" /><span className="lp-ph w2" /><span className="lp-ph w2" /></span>
            </span>
          </span>
        </span>
        <span className="lp-cal-years">
          <span className="lp-y on" />
          <span className="lp-y" />
          <span className="lp-y" />
          <span className="lp-y" />
        </span>
      </span>
    </span>
  );
}

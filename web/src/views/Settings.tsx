import { Folder as FolderIcon, FolderPlus, HardDrive } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api, ApiError } from "../api";
import { Ask, Dialog } from "../Dialog";
import { t } from "../i18n";
import { go, useAsync } from "../lib/hooks";
import { size } from "../lib/size";
import { PALETTES, type Palette, type Theme } from "../lib/theme";
import type { Folder, Library, Scan } from "../types";
import { Care, Clock, Connections, Vision } from "./More";

declare global { interface Window { pinejayDesktop?: { chooseFolder(): Promise<string | null> } } }

export function SwitchRow({ id, checked, disabled, onChange, title, children }: { id: string; checked: boolean; disabled?: boolean; onChange(v: boolean): void; title: string; children?: ReactNode }) {
  return <div className="switch-row">
    <Switch id={id} className="mt-0.5" checked={checked} disabled={disabled} onCheckedChange={onChange} />
    <div className="grid gap-0.5 min-w-0">
      <Label htmlFor={id} className="text-[15px] font-medium leading-snug cursor-pointer">{title}</Label>
      {children}
    </div>
  </div>;
}

export function useAddFolder(done: () => void) {
  const [browsing, browse] = useState(false), [error, fail] = useState("");
  const add = async (path: string) => { try { await api.addFolder(path); fail(""); browse(false); done(); } catch (e) { fail((e as Error).message); } };
  const start = async () => {
    fail("");
    if (!window.pinejayDesktop) { browse(true); return; }
    const path = await window.pinejayDesktop.chooseFolder();
    if (path) await add(path);
  };
  return { start, error, dialog: browsing ? <Browse onChoose={add} onClose={() => browse(false)} error={error} /> : null };
}

function Browse({ onChoose, onClose, error }: { onChoose(path: string): void; onClose(): void; error: string }) {
  const [path, set] = useState<string>();
  const { data, error: failed } = useAsync(() => api.browse(path), [path]);
  return <Dialog title={t.addFolder} onClose={onClose} wide>
    <p className="path here-path">{data?.path}</p>
    <ul className="browse">{data?.parent && <li><Button variant="ghost" className="w-full min-w-0 justify-start gap-2.5 min-h-[42px] px-3 font-normal" onClick={() => set(data.parent!)}><FolderIcon className="size-[18px] shrink-0 text-primary" />{t.up}</Button></li>}
      {data?.folders.map(f => <li key={f.path}><Button variant="ghost" className="w-full min-w-0 justify-start gap-2.5 min-h-[42px] px-3 font-normal" title={f.name} onClick={() => set(f.path)}><FolderIcon className="size-[18px] shrink-0 text-primary" /><span className="min-w-0 flex-1 truncate text-left">{f.name}</span></Button></li>)}
      {data && !data.folders.length && <li className="soft px-3 py-2.5">{t.noSubfolders}</li>}</ul>
    {(error || failed) ? <p className="err" role="alert">{error || (failed as Error).message}</p> : null}
    <DialogFooter className="mt-4"><Button variant="secondary" onClick={onClose}>{t.cancel}</Button><Button disabled={!data} onClick={() => onChoose(data!.path)}>{t.chooseHere}</Button></DialogFooter>
  </Dialog>;
}

export function Welcome({ onDone }: { onDone(): void }) {
  const { start, error, dialog } = useAddFolder(onDone);
  return <div className="welcome outline-none" tabIndex={-1}><img src="/icon-256.png" width={112} height={112} alt="" /><h1>{t.welcome}</h1><p>{t.welcomeHint}</p>
    <Button size="lg" className="mt-3 h-12 rounded-xl px-6 text-[17px]" onClick={() => void start()}><FolderPlus className="size-5" />{t.addFolder}</Button>{error && !dialog && <p className="err" role="alert">{error}</p>}{dialog}</div>;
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
  return <form className="welcome" onSubmit={e => { e.preventDefault(); void submit(); }}><img src="/icon-256.png" width={96} height={96} alt="" /><h1>Pinejay</h1>
    <Input className="w-[280px] h-[46px]" type="password" autoComplete="current-password" aria-label={t.password} placeholder={t.password} value={password} onChange={e => set(e.target.value)} autoFocus required />
    <Button size="lg" className="mt-3 h-12 rounded-xl px-6 text-[17px]" disabled={busy}>{t.signIn}</Button>{error && <p className="err" role="alert">{error}</p>}</form>;
}

const SEG_CLASS = "mt-2.5 rounded-[10px] bg-secondary p-[3px] gap-0.5";
const SEG_ITEM = "h-[30px] !rounded-[7px] px-3.5 text-sm font-normal text-muted-foreground hover:bg-transparent hover:text-foreground data-[state=on]:bg-background data-[state=on]:text-foreground data-[state=on]:font-medium data-[state=on]:shadow-xs";

export function Settings({ theme, setTheme, palette, setPalette, mode, library, changed, scan }: { theme: Theme; setTheme(v: Theme): void; palette: Palette; setPalette(v: Palette): void; mode: string; library?: Library; changed(): void; scan: Scan | null }) {
  const { data: folders, reload } = useAsync(api.folders, []);
  const { data: settings, reload: reread } = useAsync(api.settings, []);
  const [removing, remove] = useState<Folder | null>(null), [error, fail] = useState(""), scanning = !!scan?.running;
  const again = () => { reload(); changed(); };
  const { start, error: addError, dialog } = useAddFolder(again);
  const run = async (job: Promise<unknown>) => { try { await job; fail(""); again(); } catch (e) { fail((e as Error).message); } };
  useEffect(() => { reload(); }, [scanning, reload]);
  const seen = scan?.progress.embed, sem = library?.features.semantic_search, got = scan?.insight.semantic_download, device = scan?.insight.semantic_device, auto = library?.features.auto_adjust, faces = library?.features.people, land = scan?.relief;
  return <div className="page narrow"><header className="title"><h1>{t.settings}</h1></header>
    <section className="set"><h2>{t.folders}</h2><p className="soft">{t.foldersHint}</p>
      <ul className="folders">{folders?.map(f => <li key={f.id}><HardDrive size={20} /><div className="grow"><b>{f.name || f.path}</b><span className="soft path">{f.path}</span>
        <span className={`soft st ${f.status}`}>{t[`st_${f.status}`]}{f.status !== "pending" && `，${t.count(f.photos)}`}</span>{f.message && <span className="note">{f.message}</span>}
        {f.status === "suspicious" && <Button variant="link" className="h-auto p-0 font-normal" onClick={() => void run(api.startScan([f.id]))}>{t.acceptMissing}</Button>}</div>
        <Button variant="secondary" className="self-center" onClick={() => remove(f)}>{t.removeFolder}</Button></li>)}</ul>
      <div className="acts"><Button onClick={() => void start()}><FolderPlus className="size-4" />{t.addFolder}</Button><Button variant="secondary" disabled={scanning || !folders?.length} onClick={() => void run(api.startScan())}>{t.scanNow}</Button></div>
      <div className="form"><div className="grid gap-1.5"><Label htmlFor="scan-every">{t.scanEvery}</Label>
        <Select disabled={!settings} value={String(settings?.scan_interval_minutes ?? 30)} onValueChange={v => void run(api.saveSettings({ scan_interval_minutes: +v }).then(reread))}>
          <SelectTrigger id="scan-every" className="w-full"><SelectValue /></SelectTrigger>
          <SelectContent>
            {settings && ![0, 30, 360, 1440].includes(settings.scan_interval_minutes) && <SelectItem value={String(settings.scan_interval_minutes)}>{t.everyOther(settings.scan_interval_minutes)}</SelectItem>}
            {([30, 360, 1440, 0] as const).map(n => <SelectItem key={n} value={String(n)}>{t[`every_${n}`]}</SelectItem>)}
          </SelectContent>
        </Select></div></div>
      {(error || addError && !dialog) && <p className="err" role="alert">{error || addError}</p>}</section>
    <Separator />
    <section className="set"><h2>{t.smart}</h2><p className="soft">{t.smartHint}</p>
      <SwitchRow id="sw-semantic" checked={!!settings?.semantic_enabled} disabled={!settings || sem === "not_installed"} onChange={v => void run(api.saveSettings({ semantic_enabled: v }).then(reread))} title={t.semantic}>
        <span className="soft text-sm">{sem === "not_installed" ? t.semanticMissing : t.semanticHint}</span>
        {(sem === "ready" || sem === "preparing") && <>
          <span className="soft text-sm">{got ? `${t.working_download} ${size(got.done)} / ${size(got.total)}` : sem === "preparing" ? t.semanticPreparing : seen && (seen.done ?? 0) < (seen.total ?? 0) ? t.seenOf(seen.done ?? 0, seen.total ?? 0) : ""}</span>
          {device && device.reason !== "no_gpu_support" && <span className="soft text-sm">{t.semanticOn[device.reason ?? "gpu"]}</span>}
          {scan?.insight.semantic_problem && <span className="note">{scan.insight.semantic_problem}</span>}
        </>}
      </SwitchRow>
      {settings?.semantic_enabled && sem !== "not_installed" && <div className="form"><div className="grid gap-1.5"><Label htmlFor="semantic-model">{t.semanticModel}</Label>
        <Select value={settings.semantic_model} onValueChange={v => void run(api.saveSettings({ semantic_model: v }).then(reread))}>
          <SelectTrigger id="semantic-model" className="w-full"><SelectValue /></SelectTrigger>
          <SelectContent>
            {(["standard", "accurate"] as const).map(m => <SelectItem key={m} value={m}>{t[`model_${m}`]}</SelectItem>)}
          </SelectContent>
        </Select>
        <span className="soft small">{t.semanticModelHint}</span></div></div>}
      <Vision {...{ settings, reread, changed, library, scan }} />
      <SwitchRow id="sw-pause" checked={!!settings?.analysis_paused} disabled={!settings} onChange={v => void run(api.saveSettings({ analysis_paused: v }).then(reread))} title={t.pause}>
        <span className="soft text-sm">{t.pauseHint}</span>
      </SwitchRow></section>
    <Separator />
    <section className="set"><h2>{t.people}</h2>
      <SwitchRow id="sw-people" checked={!!settings?.people_enabled && faces !== "not_installed"} disabled={!settings || !faces || faces === "not_installed"} onChange={v => void run(api.saveSettings({ people_enabled: v }).then(reread))} title={t.peopleOnLabel}>
        <span className="soft text-sm">{faces === "not_installed" ? t.semanticMissing : faces === "off" ? t.peopleIntroHint : t.peopleOnHint}</span>
      </SwitchRow></section>
    <Separator />
    <section className="set"><h2>{t.autoAdjust}</h2>
      <SwitchRow id="sw-adjust" checked={!!settings?.auto_adjust && auto !== "not_installed"} disabled={!settings || !auto || auto === "not_installed"} onChange={v => void run(api.saveSettings({ auto_adjust: v }).then(reread))} title={t.autoAdjustOn}>
        <span className="soft text-sm">{auto === "not_installed" ? t.autoAdjustMissing : t.autoAdjustHint}</span>
      </SwitchRow></section>
    <Separator />
    <Clock {...{ settings, reread, changed }} />
    <Separator />
    <section className="set"><h2>{t.similar}</h2>
      <SwitchRow id="sw-similar" checked={!!settings?.group_similar} disabled={!settings} onChange={v => void run(api.saveSettings({ group_similar: v }).then(reread))} title={t.similarOn}>
        <span className="soft text-sm">{t.similarHint}</span>
      </SwitchRow>
      {!!library?.copies && <p className="soft after">{t.copiesAre(library.copies)} <Button variant="link" className="h-auto p-0 font-normal" onClick={() => go("/copies")}>{t.copiesSee}</Button></p>}</section>
    <Separator />
    <section className="set"><h2>{t.map}</h2>
      <SwitchRow id="sw-relief" checked={settings?.map_relief === "on" || settings?.map_relief === "auto" && !!land?.top} disabled={!settings || !land} onChange={v => void run(api.saveSettings({ map_relief: v ? "on" : "off" }).then(reread))} title={t.relief}>
        <span className="soft text-sm">{t.reliefHint}</span>
        {land?.download && <span className="soft text-sm">{`${t.working_relief} ${size(land.download.done)} / ${size(land.download.total)}`}</span>}
        {land?.problem && <span className="note">{land.problem}<br />{t.reliefRetry}</span>}
      </SwitchRow></section>
    <Separator />
    <section className="set"><h2>{t.lookAndFeel}</h2>
      <ToggleGroup type="single" value={theme} onValueChange={v => { if (v) setTheme(v as Theme); }} aria-label={t.lookAndFeel} className={SEG_CLASS}>
        {(["auto", "light", "dark"] as const).map(v => <ToggleGroupItem key={v} value={v} className={SEG_ITEM}>{t[`theme_${v}`]}</ToggleGroupItem>)}
      </ToggleGroup>
      <div className="palettes" role="group" aria-label={t.palette}>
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
            <span className="size-4 shrink-0 rounded-full bg-primary" aria-hidden="true" />
            <span>{t[`palette_${id}`]}</span>
          </Button>
        ))}
      </div>
    </section>
    <Care {...{ scan, changed }} />
    <Separator />
    <Connections />
    {mode === "password" && <><Separator /><section className="set"><Button variant="secondary" onClick={() => void api.signOut().finally(() => location.assign("/"))}>{t.signOut}</Button></section></>}
    {dialog}
    {removing && <Ask title={t.removeFolder} text={t.removeFolderAsk(removing.name || removing.path)} yes={t.removeFolder} onNo={() => remove(null)} onYes={() => { void run(api.removeFolder(removing.id)); remove(null); }} />}
  </div>;
}

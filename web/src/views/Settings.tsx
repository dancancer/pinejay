import { Folder as FolderIcon, FolderPlus, HardDrive } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { Ask, Dialog } from "../Dialog";
import { t } from "../i18n";
import { go, useAsync } from "../lib/hooks";
import { size } from "../lib/size";
import { PALETTES, type Palette, type Theme } from "../lib/theme";
import type { Folder, Library, Scan } from "../types";
import { Care, Clock, Connections, Vision } from "./More";

declare global { interface Window { pinejayDesktop?: { chooseFolder(): Promise<string | null> } } }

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
    <ul className="browse">{data?.parent && <li><button onClick={() => set(data.parent!)}><FolderIcon size={18} />{t.up}</button></li>}
      {data?.folders.map(f => <li key={f.path}><button onClick={() => set(f.path)}><FolderIcon size={18} />{f.name}</button></li>)}
      {data && !data.folders.length && <li className="soft">{t.noSubfolders}</li>}</ul>
    {(error || failed) ? <p className="err" role="alert">{error || (failed as Error).message}</p> : null}
    <div className="acts end"><button className="btn" onClick={onClose}>{t.cancel}</button><button className="btn main" disabled={!data} onClick={() => onChoose(data!.path)}>{t.chooseHere}</button></div>
  </Dialog>;
}

export function Welcome({ onDone }: { onDone(): void }) {
  const { start, error, dialog } = useAddFolder(onDone);
  return <div className="welcome"><img src="/icon-256.png" width={112} height={112} alt="" /><h1>{t.welcome}</h1><p>{t.welcomeHint}</p>
    <button className="btn main big" onClick={() => void start()}><FolderPlus size={20} />{t.addFolder}</button>{error && !dialog && <p className="err" role="alert">{error}</p>}{dialog}</div>;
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
    <input className="field" type="password" autoComplete="current-password" aria-label={t.password} placeholder={t.password} value={password} onChange={e => set(e.target.value)} autoFocus required />
    <button className="btn main big" disabled={busy}>{t.signIn}</button>{error && <p className="err" role="alert">{error}</p>}</form>;
}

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
        {f.status === "suspicious" && <button className="link" onClick={() => void run(api.startScan([f.id]))}>{t.acceptMissing}</button>}</div>
        <button className="btn" onClick={() => remove(f)}>{t.removeFolder}</button></li>)}</ul>
      <div className="acts"><button className="btn main" onClick={() => void start()}><FolderPlus size={17} />{t.addFolder}</button><button className="btn" disabled={scanning || !folders?.length} onClick={() => void run(api.startScan())}>{t.scanNow}</button></div>
      <div className="form"><label>{t.scanEvery}<select className="field" disabled={!settings} value={settings?.scan_interval_minutes ?? 30} onChange={e => void run(api.saveSettings({ scan_interval_minutes: +e.target.value }).then(reread))}>
        {settings && ![0, 30, 360, 1440].includes(settings.scan_interval_minutes) && <option value={settings.scan_interval_minutes}>{t.everyOther(settings.scan_interval_minutes)}</option>}{([30, 360, 1440, 0] as const).map(n => <option key={n} value={n}>{t[`every_${n}`]}</option>)}</select></label></div>
      {(error || addError && !dialog) && <p className="err" role="alert">{error || addError}</p>}</section>
    <section className="set"><h2>{t.smart}</h2><p className="soft">{t.smartHint}</p>
      <label className="switch"><input type="checkbox" checked={!!settings?.semantic_enabled} disabled={!settings || sem === "not_installed"} onChange={e => void run(api.saveSettings({ semantic_enabled: e.target.checked }).then(reread))} /><span><b>{t.semantic}</b><span className="soft">{sem === "not_installed" ? t.semanticMissing : t.semanticHint}</span>
        {(sem === "ready" || sem === "preparing") && <><span className="soft">{got ? `${t.working_download} ${size(got.done)} / ${size(got.total)}` : sem === "preparing" ? t.semanticPreparing : seen && (seen.done ?? 0) < (seen.total ?? 0) ? t.seenOf(seen.done ?? 0, seen.total ?? 0) : ""}</span>
          {device && device.reason !== "no_gpu_support" && <span className="soft">{t.semanticOn[device.reason ?? "gpu"]}</span>}{scan?.insight.semantic_problem && <span className="note">{scan.insight.semantic_problem}</span>}</>}</span></label>
      {settings?.semantic_enabled && sem !== "not_installed" && <div className="form"><label>{t.semanticModel}<select className="field" value={settings.semantic_model} onChange={e => void run(api.saveSettings({ semantic_model: e.target.value }).then(reread))}>
        {(["standard", "accurate"] as const).map(m => <option key={m} value={m}>{t[`model_${m}`]}</option>)}</select><span className="soft small">{t.semanticModelHint}</span></label></div>}
      <Vision {...{ settings, reread, changed, library, scan }} />
      <label className="switch"><input type="checkbox" checked={!!settings?.analysis_paused} disabled={!settings} onChange={e => void run(api.saveSettings({ analysis_paused: e.target.checked }).then(reread))} /><span><b>{t.pause}</b><span className="soft">{t.pauseHint}</span></span></label></section>
    <section className="set"><h2>{t.people}</h2>
      <label className="switch"><input type="checkbox" checked={!!settings?.people_enabled && faces !== "not_installed"} disabled={!settings || !faces || faces === "not_installed"} onChange={e => void run(api.saveSettings({ people_enabled: e.target.checked }).then(reread))} /><span><b>{t.peopleOnLabel}</b><span className="soft">{faces === "not_installed" ? t.semanticMissing : faces === "off" ? t.peopleIntroHint : t.peopleOnHint}</span></span></label></section>
    <section className="set"><h2>{t.autoAdjust}</h2>
      <label className="switch"><input type="checkbox" checked={!!settings?.auto_adjust && auto !== "not_installed"} disabled={!settings || !auto || auto === "not_installed"} onChange={e => void run(api.saveSettings({ auto_adjust: e.target.checked }).then(reread))} /><span><b>{t.autoAdjustOn}</b><span className="soft">{auto === "not_installed" ? t.autoAdjustMissing : t.autoAdjustHint}</span></span></label></section>
    <Clock {...{ settings, reread, changed }} />
    <section className="set"><h2>{t.similar}</h2>
      <label className="switch"><input type="checkbox" checked={!!settings?.group_similar} disabled={!settings} onChange={e => void run(api.saveSettings({ group_similar: e.target.checked }).then(reread))} /><span><b>{t.similarOn}</b><span className="soft">{t.similarHint}</span></span></label>
      {!!library?.copies && <p className="soft after">{t.copiesAre(library.copies)} <button className="link" onClick={() => go("/copies")}>{t.copiesSee}</button></p>}</section>
    <section className="set"><h2>{t.map}</h2>
      <label className="switch"><input type="checkbox" checked={settings?.map_relief === "on" || settings?.map_relief === "auto" && !!land?.top} disabled={!settings || !land} onChange={e => void run(api.saveSettings({ map_relief: e.target.checked ? "on" : "off" }).then(reread))} /><span><b>{t.relief}</b><span className="soft">{t.reliefHint}</span>
        {land?.download && <span className="soft">{`${t.working_relief} ${size(land.download.done)} / ${size(land.download.total)}`}</span>}{land?.problem && <span className="note">{land.problem}<br />{t.reliefRetry}</span>}</span></label></section>
    <section className="set"><h2>{t.lookAndFeel}</h2>
      <div className="seg" role="group" aria-label={t.lookAndFeel}>{(["auto", "light", "dark"] as const).map(v => <button key={v} aria-pressed={theme === v} onClick={() => setTheme(v)}>{t[`theme_${v}`]}</button>)}</div>
      <div className="palettes" role="group" aria-label={t.palette}>{PALETTES.map(id => <button key={id} className="swatch" data-palette={id} aria-pressed={palette === id} onClick={() => setPalette(id)}><span className="swatch-dot" aria-hidden="true" /><span>{t[`palette_${id}`]}</span></button>)}</div>
    </section>
    <Care {...{ scan, changed }} />
    <Connections />
    {mode === "password" && <section className="set"><button className="btn" onClick={() => void api.signOut().finally(() => location.assign("/"))}>{t.signOut}</button></section>}
    {dialog}
    {removing && <Ask title={t.removeFolder} text={t.removeFolderAsk(removing.name || removing.path)} yes={t.removeFolder} onNo={() => remove(null)} onYes={() => { void run(api.removeFolder(removing.id)); remove(null); }} />}
  </div>;
}

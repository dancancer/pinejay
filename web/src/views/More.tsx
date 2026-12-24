import { useEffect, useState, type ReactNode } from "react";
import { api, ApiError } from "../api";
import { Ask } from "../Dialog";
import { lang, t } from "../i18n";
import { useAsync } from "../lib/hooks";
import type { Library, Scan, SettingsData } from "../types";

interface Common { settings: SettingsData | undefined; reread(): void; changed(): void }
const useRun = () => {
  const [error, fail] = useState("");
  return { error, fail, run: (job: Promise<unknown>, then: () => void = () => undefined) => void job.then(() => { fail(""); then(); }, (e: Error) => fail(e.message)) };
};
const Problem = ({ children }: { children: ReactNode }) => children ? <p className="err" role="alert">{children}</p> : null;

const NO_THINKING = { chat_template_kwargs: { enable_thinking: false } };
const noThinking = (s: SettingsData) => (s.vision_extra_body.chat_template_kwargs as { enable_thinking?: boolean } | undefined)?.enable_thinking === false;

/** 同时看几张。写完离开输入框才算数，写错了恢复原来的。 */
function AtOnce({ value, onSet }: { value: number; onSet(n: number): void }) {
  const [text, type] = useState(String(value));
  useEffect(() => type(String(value)), [value]);
  const settle = () => { const n = Math.round(Number(text)); if (n >= 1 && n <= 32) { type(String(n)); if (n !== value) onSet(n); } else type(String(value)); };
  return <label>{t.visionAtOnce}<input className="field few" type="number" min={1} max={32} step={1} required value={text} onChange={e => type(e.target.value)} onBlur={settle} onKeyDown={e => { if (e.key === "Enter") settle(); }} /><span className="soft small">{t.visionAtOnceHint}</span></label>;
}

/** 看图模型：先连上服务、挑一个模型，再开始；模型在外面时要先同意把照片发过去。 */
export function Vision({ settings, reread, changed, library, scan }: Common & { library?: Library; scan: Scan | null }) {
  const [open, show] = useState(false), [url, setUrl] = useState(""), [key, setKey] = useState(""), [models, found] = useState<string[]>(), [model, choose] = useState(""), [typed, type] = useState(false), [direct, skip] = useState(false), [atOnce, together] = useState(2), [busy, work] = useState(false), [host, ask] = useState("");
  const { error, fail, run } = useRun(), on = library?.features.vision === "ready", progress = scan?.progress.vision;
  // 各管各的：连接时保存了新地址，不能把刚选好的模型和还没保存的选项冲掉
  const saved = settings && { url: settings.vision_base_url, model: settings.vision_model, direct: noThinking(settings), atOnce: settings.vision_concurrency };
  useEffect(() => { if (saved) setUrl(saved.url); }, [saved?.url]);
  useEffect(() => { if (saved?.model) choose(saved.model); }, [saved?.model]);
  useEffect(() => { if (saved) skip(saved.direct); }, [saved?.direct]);
  useEffect(() => { if (saved) together(saved.atOnce); }, [saved?.atOnce]);
  if (!settings) return null;
  const done = () => { reread(); changed(); };
  const why = (e: ApiError) => fail(e.code === "model_unreachable" ? t.visionWhy[String(e.details.reason)] ?? e.message : e.message);
  const connect = async () => {
    work(true); found(undefined);
    try {
      await api.saveSettings({ vision_enabled: false, vision_base_url: url.trim(), ...(key ? { vision_api_key: key } : {}) });
      const list = (await api.testVision()).models;
      found(list); fail(list.length ? "" : t.visionNoModel); setKey("");
      type(!list.length || !!model && !list.includes(model));
      if (!model) choose(list[0] ?? "");
    } catch (e) {
      // 有的服务不给模型列表：名称已经填好就让用户接着走，开始时会真试一次
      if (model.trim() && (e as ApiError).details?.reason === "not_found") { found([]); type(true); fail(""); setKey(""); } else why(e as ApiError);
    } finally { work(false); done(); }
  };
  const begin = async (consent = false) => {
    ask(""); work(true);
    const { chat_template_kwargs: _, ...rest } = settings.vision_extra_body;
    try {
      await api.saveSettings({ vision_model: model.trim(), vision_concurrency: atOnce, vision_extra_body: direct ? { ...rest, ...NO_THINKING } : noThinking(settings) ? rest : settings.vision_extra_body });
      await api.testVision(model.trim());
      await api.saveSettings({ vision_enabled: true, ...(consent ? { vision_upload_consent: true } : {}) });
      fail(""); show(false); found(undefined);
    } catch (e) { if ((e as ApiError).code === "upload_consent_required") ask(String((e as ApiError).details.host)); else why(e as ApiError); } finally { work(false); done(); }
  };
  return <div className="sub"><h3>{t.vision}</h3>
    {on && !open ? <><p className="soft">{t.visionOn(settings.vision_model)}{progress?.total ? ` ${t.visionDone(progress.done ?? 0, progress.total)}` : ""}</p>{scan?.insight.waiting_for_model && <p className="note">{t.visionWaiting}</p>}
      <label className="switch"><input type="checkbox" checked={settings.guess_places} onChange={e => run(api.saveSettings({ guess_places: e.target.checked }), done)} /><span><b>{t.guessPlaces}</b><span className="soft">{t.guessPlacesHint}</span></span></label>
      <div className="form"><AtOnce value={settings.vision_concurrency} onSet={n => run(api.saveSettings({ vision_concurrency: n }), done)} /></div>
      <div className="acts"><button className="btn" onClick={() => show(true)}>{t.visionChange}</button><button className="btn" onClick={() => run(api.saveSettings({ vision_enabled: false }), done)}>{t.visionStop}</button></div></>
      : <><p className="soft">{t.visionHint}</p>{!open ? <div className="acts"><button className="btn" onClick={() => show(true)}>{t.visionSetUp}</button></div>
        : <form className="form" onSubmit={e => { e.preventDefault(); if (models) void begin(); else void connect(); }}>
          <label>{t.visionUrl}<input className="field" type="url" required placeholder="http://127.0.0.1:11434/v1" value={url} onChange={e => { setUrl(e.target.value); found(undefined); }} /></label>
          <p className="soft small">{t.visionUrlHint}</p>
          <label>{t.visionKey}<input className="field" type="password" autoComplete="off" placeholder={settings.vision_api_key_set ? t.visionKeySet : t.visionKeyNone} value={key} onChange={e => { setKey(e.target.value); found(undefined); }} /></label>
          <label>{t.visionModel}{models && models.length > 0 && !typed
            ? <select className="field" value={model} onChange={e => e.target.value ? choose(e.target.value) : (type(true), choose(""))}>{models.map(m => <option key={m}>{m}</option>)}<option value="">{t.visionTyped}…</option></select>
            : <input className="field" required={!!models} autoComplete="off" spellCheck={false} value={model} onChange={e => choose(e.target.value)} />}</label>
          {!models && <p className="soft small">{t.visionModelHint}</p>}
          <AtOnce value={atOnce} onSet={together} />
          <label className="switch"><input type="checkbox" checked={direct} onChange={e => skip(e.target.checked)} /><span><b>{t.visionDirect}</b><span className="soft">{t.visionDirectHint}</span></span></label>
          <div className="acts"><button className="btn main" disabled={busy}>{busy ? models ? t.visionTrying : t.connecting : models ? t.visionStart : t.connect}</button><button type="button" className="btn" onClick={() => { show(false); found(undefined); fail(""); }}>{t.cancel}</button></div></form>}</>}
    <Problem>{error}</Problem>
    {host && <Ask title={t.visionOutside} text={t.visionOutsideAsk(host)} yes={t.visionAgree} onNo={() => ask("")} onYes={() => void begin(true)} />}</div>;
}

const zones = (): string[] => (Intl as unknown as { supportedValuesOf?(k: string): string[] }).supportedValuesOf?.("timeZone") ?? [];
/** 差多少时间，用最大的两级说：3 年 40 天、2 小时 5 分。 */
export function gap(seconds: number): string {
  let left = Math.abs(seconds);
  const parts: string[] = [];
  for (const [unit, size] of [["year", 31536000], ["day", 86400], ["hour", 3600], ["minute", 60]] as const) {
    const n = Math.floor(left / size);
    left -= n * size;
    if (n && parts.length < 2) parts.push(new Intl.NumberFormat(lang === "zh" ? "zh-CN" : "en", { style: "unit", unit, unitDisplay: "long" }).format(n));
  }
  return parts.join(" ");
}

export function Clock({ settings, reread, changed }: Common) {
  const { data: rules, reload } = useAsync(api.clockRules, []), { error, run } = useRun();
  if (!settings) return null;
  const here = Intl.DateTimeFormat().resolvedOptions().timeZone, done = () => { reread(); reload(); changed(); };
  return <section className="set"><h2>{t.clock}</h2><p className="soft">{t.clockHint}</p>
    <div className="form"><label>{t.homeZone}<select className="field" value={settings.home_timezone} onChange={e => run(api.saveSettings({ home_timezone: e.target.value }), done)}><option value="">{t.zoneAuto(here)}</option>{zones().map(z => <option key={z}>{z}</option>)}</select></label></div>
    <label className="switch"><input type="checkbox" checked={settings.camera_clock === "home"} onChange={e => run(api.saveSettings({ camera_clock: e.target.checked ? "home" : "local" }), done)} /><span><b>{t.clockHome}</b><span className="soft">{t.clockHomeHint}</span></span></label>
    {!!rules?.length && <ul className="lines">{rules.map((r, i) => <li key={i}><div className="grow"><b>{r.model}</b><span className="soft">{[r.dir, r.from && r.to ? r.from.slice(0, 10) === r.to.slice(0, 10) ? r.from.slice(0, 10) : `${r.from.slice(0, 10)} – ${r.to.slice(0, 10)}` : !r.dir && t.clockAll].filter(Boolean).join("，")}</span><span className="soft">{t.clockMoved(gap(r.offset_s), r.offset_s > 0)}</span></div>
      <button className="btn" onClick={() => run(api.saveClockRules(rules.filter(x => x !== r)), done)}>{t.clockUndo}</button></li>)}</ul>}
    <Problem>{error}</Problem></section>;
}

export function Care({ scan, changed }: { scan: Scan | null; changed(): void }) {
  const failed = Object.values(scan?.progress ?? {}).reduce<number>((n, p) => n + (typeof p === "object" ? p.failed ?? 0 : 0), 0);
  const { data: problems, reload } = useAsync(() => failed ? api.problems() : Promise.resolve(undefined), [failed]), { data: backups, reload: again } = useAsync(api.backups, []), { error, run } = useRun();
  const last = backups?.backups[0]?.name.match(/(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)/);
  return <>{!!problems?.total && <section className="set"><h2>{t.problems}</h2><p className="soft">{t.problemsHint(problems.total)}</p>
    <ul className="lines short">{problems.problems.map(p => <li key={`${p.photo_id} ${p.stage}`}><div className="grow"><span className="path">{p.rel_path ?? p.photo_id}</span><span className="soft" title={p.message ?? ""}>{t[`failed_${p.stage}`]}</span></div></li>)}</ul>
    <div className="acts"><button className="btn" onClick={() => run(api.retryProblems(), () => { reload(); changed(); })}>{t.retryAll}</button></div></section>}
    <section className="set"><h2>{t.backup}</h2><p className="soft">{t.backupHint}</p>
      {backups && <p>{last ? t.backupLast(t.day(new Date(+last[1]!, +last[2]! - 1, +last[3]!)), `${last[4]}:${last[5]}`, backups.backups.length) : t.backupNone}</p>}{backups && <p className="soft path small">{backups.folder}</p>}
      <div className="acts"><button className="btn" onClick={() => run(api.makeBackup(), again)}>{t.backupNow}</button></div><Problem>{error}</Problem></section></>;
}

export function Connections() {
  const { data: tokens, reload } = useAsync(api.tokens, []), [name, set] = useState(""), [fresh, made] = useState<{ name: string; token: string }>(), [copied, copy] = useState(false), { error, fail, run } = useRun();
  const create = () => void api.createToken(name.trim()).then(x => { made(x); copy(false); set(""); fail(""); reload(); }, (e: Error) => fail(e.message));
  return <section className="set"><h2>{t.connections}</h2><p className="soft">{t.connectionsHint}</p><p className="soft path small">{t.connectionsAddress(`${location.origin}/mcp`)}</p>
    {!!tokens?.length && <ul className="lines">{tokens.map(x => <li key={x.id}><div className="grow"><b>{x.name}</b><span className="soft">{t.tokenSeen(t.day(new Date(x.seen_at)))}</span></div><button className="btn" onClick={() => run(api.deleteToken(x.id), reload)}>{t.tokenRevoke}</button></li>)}</ul>}
    {fresh && <div className="fresh"><p><b>{fresh.name}</b> {t.tokenOnce}</p><code className="path">{fresh.token}</code><div className="acts"><button className="btn" onClick={() => void navigator.clipboard.writeText(fresh.token).then(() => copy(true), () => fail(t.tokenCopyFailed))}>{copied ? t.copied : t.copy}</button><button className="btn" onClick={() => made(undefined)}>{t.done}</button></div></div>}
    <form className="row" onSubmit={e => { e.preventDefault(); create(); }}><input className="field" required maxLength={100} aria-label={t.tokenName} placeholder={t.tokenName} value={name} onChange={e => set(e.target.value)} /><button className="btn" disabled={!name.trim()}>{t.tokenCreate}</button></form>
    <Problem>{error}</Problem></section>;
}

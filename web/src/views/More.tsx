import { Download, Loader2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { api, ApiError } from "../api";
import { Ask, Dialog } from "../Dialog";
import { lang, t } from "../i18n";
import { copyText } from "../lib/copy";
import { useAsync } from "../lib/hooks";
import { size } from "../lib/size";
import type { Backups, Library, Scan, SettingsData } from "../types";
import { SwitchRow } from "./Settings";

interface Common { settings: SettingsData | undefined; reread(): void; changed(): void }
const useRun = () => {
  const [error, fail] = useState("");
  return { error, fail, run: (job: Promise<unknown>, then: () => void = () => undefined) => void job.then(() => { fail(""); then(); }, (e: Error) => fail(e.message)) };
};

const NO_THINKING = { chat_template_kwargs: { enable_thinking: false } };
const noThinking = (s: SettingsData) => (s.vision_extra_body.chat_template_kwargs as { enable_thinking?: boolean } | undefined)?.enable_thinking === false;
const TYPED_VALUE = "__typed__";

/** 同时看几张。写完离开输入框才算数，写错了恢复原来的。 */
function AtOnce({ id, value, onSet }: { id: string; value: number; onSet(n: number): void }) {
  const [text, type] = useState(String(value));
  useEffect(() => type(String(value)), [value]);
  const settle = () => { const n = Math.round(Number(text)); if (n >= 1 && n <= 32) { type(String(n)); if (n !== value) onSet(n); } else type(String(value)); };
  return <div className="grid gap-1.5">
    <Label htmlFor={id}>{t.visionAtOnce}</Label>
    <Input id={id} className="w-24" type="number" min={1} max={32} step={1} required value={text} onChange={e => type(e.target.value)} onBlur={settle} onKeyDown={e => { if (e.key === "Enter") settle(); }} />
    <span className="soft small">{t.visionAtOnceHint}</span>
  </div>;
}

/** 看图模型：先连上服务、挑一个模型，再开始；模型在外面时要先同意把照片发过去。 */
export function Vision({ settings, reread, changed, library, scan }: Common & { library?: Library; scan: Scan | null }) {
  const [open, show] = useState(false), [url, setUrl] = useState(""), [key, setKey] = useState(""), [models, found] = useState<string[]>(), [model, choose] = useState(""), [typed, type] = useState(false), [busy, work] = useState(false), [host, ask] = useState("");
  const { error, fail, run } = useRun(), on = library?.features.vision === "ready", progress = scan?.progress.vision;
  // 各管各的：连接时保存了新地址，不能把刚选好的模型冲掉
  const saved = settings && { url: settings.vision_base_url, model: settings.vision_model };
  useEffect(() => { if (saved) setUrl(saved.url); }, [saved?.url]);
  useEffect(() => { if (saved?.model) choose(saved.model); }, [saved?.model]);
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
    try {
      await api.saveSettings({ vision_model: model.trim() });
      await api.testVision(model.trim());
      await api.saveSettings({ vision_enabled: true, ...(consent ? { vision_upload_consent: true } : {}) });
      fail(""); show(false); found(undefined);
    } catch (e) { if ((e as ApiError).code === "upload_consent_required") ask(String((e as ApiError).details.host)); else why(e as ApiError); } finally { work(false); done(); }
  };
  return <div className="sub"><h3>{t.vision}</h3>
    {on && !open ? <><p className="soft">{t.visionOn(settings.vision_model)}{progress?.total ? ` ${t.visionDone(progress.done ?? 0, progress.total)}` : ""}</p>{scan?.insight.waiting_for_model && <p className="note">{t.visionWaiting}</p>}
      <SwitchRow id="sw-guess-places" checked={settings.guess_places} onChange={v => run(api.saveSettings({ guess_places: v }), done)} title={t.guessPlaces}>
        <span className="soft text-sm">{t.guessPlacesHint}</span>
      </SwitchRow>
      <div className="acts"><Button variant="secondary" onClick={() => show(true)}>{t.visionChange}</Button><Button variant="secondary" onClick={() => run(api.saveSettings({ vision_enabled: false }), done)}>{t.visionStop}</Button></div></>
      : <><p className="soft">{t.visionHint}</p>{!open ? <div className="acts"><Button variant="secondary" onClick={() => show(true)}>{t.visionSetUp}</Button></div>
        : <form className="form" onSubmit={e => { e.preventDefault(); if (models) void begin(); else void connect(); }}>
          <div className="grid gap-1.5"><Label htmlFor="vision-url">{t.visionUrl}</Label><Input id="vision-url" type="url" required placeholder="http://127.0.0.1:11434/v1" value={url} onChange={e => { setUrl(e.target.value); found(undefined); }} /></div>
          <p className="soft small">{t.visionUrlHint}</p>
          <div className="grid gap-1.5"><Label htmlFor="vision-key">{t.visionKey}</Label><Input id="vision-key" type="password" autoComplete="off" placeholder={settings.vision_api_key_set ? t.visionKeySet : t.visionKeyNone} value={key} onChange={e => { setKey(e.target.value); found(undefined); }} /></div>
          <div className="grid gap-1.5"><Label htmlFor="vision-model">{t.visionModel}</Label>{models && models.length > 0 && !typed
            ? <Select value={model || TYPED_VALUE} onValueChange={v => v === TYPED_VALUE ? (type(true), choose("")) : choose(v)}>
                <SelectTrigger id="vision-model" className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>{models.map(m => <SelectItem key={m} value={m}>{m}</SelectItem>)}<SelectItem value={TYPED_VALUE}>{t.visionTyped}…</SelectItem></SelectContent>
              </Select>
            : <Input id="vision-model" required={!!models} autoComplete="off" spellCheck={false} value={model} onChange={e => choose(e.target.value)} />}</div>
          {!models && <p className="soft small">{t.visionModelHint}</p>}
          <div className="acts"><Button type="submit" disabled={busy}>{busy ? models ? t.visionTrying : t.connecting : models ? t.visionStart : t.connect}</Button><Button type="button" variant="secondary" onClick={() => { show(false); found(undefined); fail(""); }}>{t.cancel}</Button></div></form>}</>}
    <ErrorMsg>{error}</ErrorMsg>
    {host && <Ask title={t.visionOutside} text={t.visionOutsideAsk(host)} yes={t.visionAgree} onNo={() => ask("")} onYes={() => void begin(true)} />}</div>;
}

/** 修图服务：另一台机器替这台设备跑 RawLab。先试通再保存，填错了不影响正在用的。 */
export function AdjustElsewhere({ settings, reread, changed, scan }: Common & { scan: Scan | null }) {
  const [open, show] = useState(false), [url, setUrl] = useState(""), [key, setKey] = useState(""), [busy, work] = useState(false);
  const { error, fail, run } = useRun(), saved = settings?.adjust_url;
  useEffect(() => { if (saved !== undefined) setUrl(saved); }, [saved]);
  if (!settings) return null;
  const done = () => { reread(); changed(); };
  const connect = async () => {
    work(true);
    try {
      const service = { adjust_url: url.trim(), ...(key ? { adjust_key: key } : {}) };
      await api.testAdjust(service);
      await api.saveSettings(service);
      fail(""); setKey(""); show(false);
    } catch (e) {
      const a = e as ApiError;
      fail(a.code === "adjust_unreachable" && t.adjustWhy[String(a.details.reason)] ? [a.details.host, t.adjustWhy[String(a.details.reason)]].filter(Boolean).join(" ") : a.message);
    } finally { work(false); done(); }
  };
  const problem = scan?.insight.adjust_problem;
  return <div className="sub"><h3>{t.adjustOther}</h3>
    {saved && !open ? <><p className="soft">{t.adjustOn(saved.split(" ").map(u => new URL(u).host).join(t.roleJoin))}</p>{problem && <p className="note">{t.adjustDown(problem)}</p>}
      <div className="acts"><Button variant="secondary" onClick={() => show(true)}>{t.visionChange}</Button><Button variant="secondary" onClick={() => run(api.saveSettings({ adjust_url: "" }), done)}>{t.adjustBack}</Button></div></>
      : <><p className="soft">{t.adjustOtherHint}</p>{!open ? <div className="acts"><Button variant="secondary" onClick={() => show(true)}>{t.adjustSetUp}</Button></div>
        : <form className="form" onSubmit={e => { e.preventDefault(); void connect(); }}>
          <div className="grid gap-1.5"><Label htmlFor="adjust-url">{t.visionUrl}</Label><Input id="adjust-url" type="text" inputMode="url" spellCheck={false} required placeholder={t.adjustUrlHint} value={url} onChange={e => setUrl(e.target.value)} /></div>
          <div className="grid gap-1.5"><Label htmlFor="adjust-key">{t.visionKey}</Label><Input id="adjust-key" type="password" autoComplete="off" required={!settings.adjust_key_set} placeholder={settings.adjust_key_set ? t.visionKeySet : t.adjustKeyNeed} value={key} onChange={e => setKey(e.target.value)} /></div>
          <div className="acts"><Button type="submit" disabled={busy}>{busy ? t.connecting : t.adjustUse}</Button><Button type="button" variant="secondary" onClick={() => { show(false); fail(""); }}>{t.cancel}</Button></div></form>}</>}
    <ErrorMsg>{error}</ErrorMsg></div>;
}

/** 看图模型的高级参数，收在设置页最下面的“高级”里，修改后立即保存。 */
export function VisionAdvanced({ settings, reread, changed }: Common) {
  const { error, run } = useRun();
  if (!settings) return null;
  const done = () => { reread(); changed(); };
  const toggleDirect = (v: boolean) => {
    const { chat_template_kwargs: _, ...rest } = settings.vision_extra_body;
    run(api.saveSettings({ vision_extra_body: v ? { ...rest, ...NO_THINKING } : noThinking(settings) ? rest : settings.vision_extra_body }), done);
  };
  return <div className="sub"><h3>{t.visionAdvanced}</h3>
    <div className="form">
      <AtOnce id="vision-at-once" value={settings.vision_concurrency} onSet={n => run(api.saveSettings({ vision_concurrency: n }), done)} />
      <SwitchRow id="sw-vision-direct" checked={noThinking(settings)} onChange={toggleDirect} title={t.visionDirect}>
        <span className="soft small">{t.visionDirectHint}</span>
      </SwitchRow>
    </div>
    <ErrorMsg>{error}</ErrorMsg>
  </div>;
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
  return <section id="set-clock" className="set"><h2>{t.clock}</h2><div className="set-body"><p className="soft">{t.clockHint}</p>
    <div className="form"><div className="grid gap-1.5"><Label htmlFor="home-zone">{t.homeZone}</Label>
      <NativeSelect id="home-zone" className="w-full" value={settings.home_timezone} onChange={e => run(api.saveSettings({ home_timezone: e.target.value }), done)}>
        <NativeSelectOption value="">{t.zoneAuto(here)}</NativeSelectOption>
        {zones().map(z => <NativeSelectOption key={z} value={z}>{z}</NativeSelectOption>)}
      </NativeSelect></div></div>
    <SwitchRow id="sw-clock-home" checked={settings.camera_clock === "home"} onChange={v => run(api.saveSettings({ camera_clock: v ? "home" : "local" }), done)} title={t.clockHome}>
      <span className="soft small">{t.clockHomeHint}</span>
    </SwitchRow>
    {!!rules?.length && <ul className="lines">{rules.map((r, i) => <li key={i}><div className="grow"><b>{r.model}</b><span className="soft">{[r.dir, r.from && r.to ? r.from.slice(0, 10) === r.to.slice(0, 10) ? r.from.slice(0, 10) : `${r.from.slice(0, 10)} – ${r.to.slice(0, 10)}` : !r.dir && t.clockAll].filter(Boolean).join("，")}</span><span className="soft">{t.clockMoved(gap(r.offset_s), r.offset_s > 0)}</span></div>
      <Button variant="secondary" onClick={() => run(api.saveClockRules(rules.filter(x => x !== r)), done)}>{t.clockUndo}</Button></li>)}</ul>}
    <ErrorMsg>{error}</ErrorMsg></div></section>;
}

function formatBackupTime(name: string): string {
  const m = name.match(/(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)/);
  return m ? `${t.day(new Date(+m[1]!, +m[2]! - 1, +m[3]!))} ${m[4]}:${m[5]}:${m[6]}` : name;
}

const RESTORE_TIMEOUT_MS = 120_000;

function restoreErrorText(reason: string | null | undefined): string {
  return (reason && t.backupRestoreWhy[reason]) || t.backupRestoreFailed;
}

function restoreApiError(e: unknown): string {
  if (e instanceof ApiError) {
    const detailReason = typeof e.details.reason === "string" ? e.details.reason : undefined;
    const codeReason = e.code === "not_found" ? "missing" : e.code === "invalid_backup" ? "bad_backup" : e.code === "incompatible_backup" ? "newer_version" : undefined;
    const known = detailReason ?? codeReason;
    if (known && t.backupRestoreWhy[known]) return t.backupRestoreWhy[known];
    if (e.message) return e.message;
  }
  return t.backupRestoreFailed;
}

function RestoreBackupDialog({ backups, onDone, onClose, returnFocus }: { backups: Backups["backups"]; onDone(): void; onClose(): void; returnFocus?: HTMLElement | null }) {
  const [selected, setSelected] = useState(backups[0]?.name ?? "");
  const [step, setStep] = useState<"pick" | "confirm" | "working" | "timeout">("pick");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const cancelledRef = useRef(false);
  useEffect(() => () => { cancelledRef.current = true; }, []);

  const startRestore = async () => {
    setBusy(true);
    setError("");
    try {
      const { id } = await api.restoreBackup(selected);
      setStep("working");
      const started = Date.now();
      while (!cancelledRef.current) {
        if (Date.now() - started >= RESTORE_TIMEOUT_MS) {
          setStep("timeout");
          setBusy(false);
          return;
        }
        await new Promise(r => setTimeout(r, 500));
        if (cancelledRef.current) return;
        try {
          const res = await api.backups(AbortSignal.timeout(3000));
          const last = res.last_restore;
          if (last && (id ? last.id === id : last.name === selected)) {
            if (last.ok) {
              sessionStorage.setItem("pinejay_restored", "1");
              location.reload();
              return;
            }
              setError(restoreErrorText(last.reason));
              setStep("confirm");
              setBusy(false);
              onDone();
              return;
            }
          } catch {
            // 服务重启过程中会短暂断连，继续等它起来
          }
        }
    } catch (e) {
      setError(restoreApiError(e));
      setBusy(false);
    }
  };

  const title = step === "confirm" ? t.backupRestoreConfirmTitle : t.backupRestore;
  return (
    <Dialog title={title} onClose={() => { if (step !== "working") onClose(); }} returnFocus={returnFocus}>
      {step === "pick" && (
        <>
          <RadioGroup value={selected} onValueChange={v => { setSelected(v); setError(""); }} aria-label={t.backupRestorePick} className="max-h-64 overflow-y-auto gap-1.5 pr-1">
            {backups.map(b => (
              <label
                key={b.name}
                htmlFor={`bak-${b.name}`}
                className="flex cursor-pointer items-center gap-3 rounded-lg border border-border px-3 py-2.5 text-sm transition-colors hover:bg-secondary/60 has-[[data-state=checked]]:border-primary has-[[data-state=checked]]:bg-accent has-[[data-state=checked]]:text-accent-foreground"
              >
                <RadioGroupItem id={`bak-${b.name}`} value={b.name} />
                <span className="min-w-0 flex-1 num">{formatBackupTime(b.name)}</span>
                <span className="shrink-0 text-xs text-muted-foreground num">{size(b.size)}</span>
              </label>
            ))}
          </RadioGroup>
          <ErrorMsg>{error}</ErrorMsg>
          <DialogFooter className="mt-2">
            <Button type="button" variant="secondary" onClick={onClose}>{t.cancel}</Button>
            <Button type="button" disabled={!selected} onClick={() => { setError(""); setStep("confirm"); }}>{t.backupRestoreGo}</Button>
          </DialogFooter>
        </>
      )}
      {step === "confirm" && (
        <>
          <p className="text-[15px] leading-relaxed text-foreground">{t.backupRestoreAsk(formatBackupTime(selected))}</p>
          <ErrorMsg>{error}</ErrorMsg>
          <DialogFooter className="mt-2">
            <Button type="button" variant="secondary" disabled={busy} onClick={() => { setError(""); setStep("pick"); }}>{t.back}</Button>
            <Button type="button" variant="destructive" disabled={busy} onClick={() => void startRestore()}>{t.backupRestoreGo}</Button>
          </DialogFooter>
        </>
      )}
      {step === "working" && (
        <div className="flex items-center gap-3 py-2" role="status" aria-live="polite">
          <Loader2 className="size-5 shrink-0 animate-spin motion-reduce:animate-none text-primary" aria-hidden="true" />
          <div className="grid gap-1">
            <p className="text-[15px] font-medium text-foreground">{t.backupRestoreWorking}</p>
            <p className="text-sm text-muted-foreground">{t.backupRestoreWorkingHint}</p>
          </div>
        </div>
      )}
      {step === "timeout" && (
        <>
          <ErrorMsg>{t.backupRestoreTimeout}</ErrorMsg>
          <DialogFooter className="mt-2">
            <Button type="button" variant="secondary" onClick={onClose}>{t.close}</Button>
          </DialogFooter>
        </>
      )}
    </Dialog>
  );
}

export function Care({ scan, changed }: { scan: Scan | null; changed(): void }) {
  const failed = Object.values(scan?.progress ?? {}).reduce<number>((n, p) => n + (typeof p === "object" ? p.failed ?? 0 : 0), 0);
  const { data: problems, reload } = useAsync(() => failed ? api.problems() : Promise.resolve(undefined), [failed]), { data: backups, reload: again } = useAsync(api.backups, []), { error, run } = useRun();
  const [restoring, setRestoring] = useState(false), [restoreReturn, setRestoreReturn] = useState<HTMLElement | null>(null);
  const last = backups?.backups[0]?.name.match(/(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)/);
  return <>{!!problems?.total && <><Separator /><section className="set"><h2>{t.problems}</h2><div className="set-body"><p className="soft">{t.problemsHint(problems.total)}</p>
    <ul className="lines short">{problems.problems.map(p => <li key={`${p.photo_id} ${p.stage}`}><div className="grow"><span className="path">{p.rel_path ?? p.photo_id}</span><span className="soft" title={p.message ?? ""}>{t[`failed_${p.stage}`]}</span></div></li>)}</ul>
    <div className="acts"><Button variant="secondary" onClick={() => run(api.retryProblems(), () => { reload(); changed(); })}>{t.retryAll}</Button></div></div></section></>}
    <Separator />
    <section id="set-backup" className="set"><h2>{t.backup}</h2><div className="set-body"><p className="soft">{t.backupHint}</p>
      {backups && <p className="mt-2 num">{last ? t.backupLast(t.day(new Date(+last[1]!, +last[2]! - 1, +last[3]!)), `${last[4]}:${last[5]}`, backups.backups.length) : t.backupNone}</p>}{backups && <p className="soft path small">{backups.folder}</p>}
      <div className="acts">
        <Button variant="secondary" onClick={() => run(api.makeBackup(), again)}>{t.backupNow}</Button>
        {!!backups?.backups.length && <Button variant="secondary" onClick={() => { setRestoreReturn(document.activeElement as HTMLElement | null); setRestoring(true); }}>{t.backupRestore}</Button>}
        <Button variant="secondary" asChild><a href="/api/v1/backups/export" download><Download className="size-4" />{t.exportResults}</a></Button>
      </div>
      <p className="soft small mt-2">{t.exportResultsHint}</p>
      <ErrorMsg>{error}</ErrorMsg></div></section>
    {restoring && backups && <RestoreBackupDialog backups={backups.backups} onDone={again} onClose={() => setRestoring(false)} returnFocus={restoreReturn} />}</>;
}

export function Connections() {
  const { data: tokens, reload } = useAsync(api.tokens, []), [name, set] = useState(""), [fresh, made] = useState<{ name: string; token: string }>(), [copied, copy] = useState(false), { error, fail, run } = useRun();
  const codeRef = useRef<HTMLElement>(null);
  const create = () => void api.createToken(name.trim()).then(x => { made(x); copy(false); set(""); fail(""); reload(); }, (e: Error) => fail(e.message));
  const copyToken = async () => {
    if (!fresh) return;
    if (await copyText(fresh.token, codeRef.current)) { copy(true); fail(""); }
    else { copy(false); fail(t.copyManual); }
  };
  return <div className="sub"><h3>{t.connections}</h3><p className="soft">{t.connectionsHint}</p><p className="soft path small">{t.connectionsAddress(`${location.origin}/mcp`)}</p>
    {!!tokens?.length && <ul className="lines">{tokens.map(x => <li key={x.id}><div className="grow"><b>{x.name}</b><span className="soft">{t.tokenSeen(t.day(new Date(x.seen_at)))}</span></div><Button variant="secondary" onClick={() => run(api.deleteToken(x.id), reload)}>{t.tokenRevoke}</Button></li>)}</ul>}
    {fresh && <div className="fresh"><p><b>{fresh.name}</b> {t.tokenOnce}</p><code ref={codeRef} className="path">{fresh.token}</code><div className="acts"><Button variant="outline" className="bg-popover" onClick={() => void copyToken()}>{copied ? t.copied : t.copy}</Button><Button variant="outline" className="bg-popover" onClick={() => made(undefined)}>{t.done}</Button></div></div>}
    <form className="row" onSubmit={e => { e.preventDefault(); create(); }}><Input required maxLength={100} aria-label={t.tokenName} placeholder={t.tokenName} value={name} onChange={e => set(e.target.value)} /><Button type="submit" variant="secondary" disabled={!name.trim()}>{t.tokenCreate}</Button></form>
    <ErrorMsg>{error}</ErrorMsg></div>;
}

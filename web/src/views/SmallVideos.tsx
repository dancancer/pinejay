import { useEffect, useState } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { api } from "../api";
import { Ask } from "../Dialog";
import { t } from "../i18n";
import { size } from "../lib/size";
import type { SmallFolder, SmallVideos } from "../types";
import { SwitchRow } from "./Settings";

const LIMITS = [10, 20, 50, 100, 200, 500, 1000];

/** 设置里的“小视频”：全部已选的、进度、占用空间，能取消某个、暂停、改上限、全部删除。 */
export function SmallVideosSection() {
  const [data, setData] = useState<SmallVideos | null>(null), [error, fail] = useState("");
  const [asking, ask] = useState<SmallFolder | "all" | null>(null), [turn, bump] = useState(0);
  const working = data?.state.state === "working";
  useEffect(() => {
    let live = true;
    api.smallVideos().then(d => { if (live) setData(d); }, (e: Error) => { if (live) fail(e.message); });
    // 正在生成时 3 秒看一次进度，其余时候半分钟
    const timer = setTimeout(() => bump(n => n + 1), working ? 3000 : 30000);
    return () => { live = false; clearTimeout(timer); };
  }, [turn, working]);
  const run = async (job: Promise<SmallVideos | unknown>) => {
    try { const d = await job; fail(""); if (d && typeof d === "object" && "folders" in d) setData(d as SmallVideos); else bump(n => n + 1); } catch (e) { fail((e as Error).message); }
  };
  const st = data?.state;
  const pct = st?.progress ? `${Math.round(st.progress * 100)}%` : "";
  const note = !data ? "" : !data.available ? t.small_unavailable : data.paused ? t.small_paused
    : st?.state === "working" ? t.smallWorkingOn(st.name ?? "", pct)
    : st && st.state !== "idle" && `small_${st.state}` in t ? t[`small_${st.state}` as "small_full"]
    : data.folders.length && data.folders.every(f => f.done + f.failed >= f.total) ? t.small_idle : "";
  const limits = data && !LIMITS.includes(data.limit_gb) ? [...LIMITS, data.limit_gb].sort((a, b) => a - b) : LIMITS;
  const label = (f: SmallFolder) => f.dir ? `${f.name} / ${f.dir}` : f.name;
  return <section id="set-small" className="set"><h2>{t.smallTitle}</h2><div className="set-body"><p className="soft">{t.smallHint}</p>
    {data && !data.folders.length && <p className="soft">{t.smallNone}</p>}
    {!!data?.folders.length && <ul className="lines">{data.folders.map(f => <li key={`${f.folder_id}/${f.dir}`}><div className="grow">
      <b className="path">{label(f)}</b>
      <span className="soft num">{[t.smallProgress(f.done, f.total), f.bytes ? size(f.bytes) : "", f.failed ? t.smallFailed(f.failed) : "", f.unread ? t.smallUnreadShort(f.unread) : ""].filter(Boolean).join(" · ")}</span>
      {f.total > 0 && <Progress value={(f.done / f.total) * 100} aria-label={label(f)} className="mt-1 h-1 max-w-[320px]" />}
    </div><Button variant="secondary" aria-label={`${t.smallCancel} ${label(f)}`} onClick={() => ask(f)}>{t.smallCancel}</Button></li>)}</ul>}
    {note && <p className="note num" role="status">{note}</p>}
    {data && <p className="soft num">{t.smallUsed(size(data.used_bytes))}</p>}
    <div className="form"><div className="grid gap-1.5"><Label htmlFor="small-limit">{t.smallLimit}</Label>
      <Select disabled={!data} value={String(data?.limit_gb ?? 50)} onValueChange={v => void run(api.saveSettings({ small_video_limit_gb: +v }))}>
        <SelectTrigger id="small-limit" className="w-full"><SelectValue /></SelectTrigger>
        <SelectContent>{limits.map(n => <SelectItem key={n} value={String(n)}>{t.smallLimitGb(n)}</SelectItem>)}</SelectContent>
      </Select></div></div>
    <SwitchRow id="sw-small-pause" checked={!!data?.paused} disabled={!data} onChange={v => void run(api.saveSettings({ small_video_paused: v }))} title={t.smallPause}>
      <span className="soft small">{t.smallPauseHint}</span>
    </SwitchRow>
    {!!(data?.used_bytes || data?.folders.length) && <div className="acts"><Button variant="secondary" onClick={() => ask("all")}>{t.smallClear}</Button></div>}
    <ErrorMsg>{error}</ErrorMsg>
    {asking && <Ask title={asking === "all" ? t.smallClear : t.smallCancel} text={asking === "all" ? t.smallClearAsk : t.smallCancelAsk(label(asking), asking.done)}
      yes={asking === "all" ? t.smallClear : t.smallCancelYes} onNo={() => ask(null)}
      onYes={() => { const a = asking; ask(null); void run(a === "all" ? api.smallClear() : api.smallUnselect(a.folder_id, a.dir)); }} />}
  </div></section>;
}

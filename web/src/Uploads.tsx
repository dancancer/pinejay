import { Upload, X } from "lucide-react";
import { useEffect, useRef, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Progress } from "@/components/ui/progress";
import { api, putUpload } from "./api";
import { lang, t } from "./i18n";
import { fingerprint } from "./lib/fingerprint";
import { go } from "./lib/hooks";
import { useCan } from "./lib/permissions";
import { ACCEPT, maybeConverted, Uploader } from "./lib/uploads";
import { folderUrl } from "./views/Folders";

const uploader = new Uploader({
  async have(files) {
    const prints: string[] = [];
    for (const f of files) prints.push(await fingerprint(f).catch(() => "")); // 读不出来的留给上传时报错
    const asked = [...new Set(prints.filter(Boolean))];
    const matches = asked.length ? await api.inLibrary(asked) : {};
    return prints.map(p => { const hit = matches[p]; return Array.isArray(hit) ? hit.length > 0 : !!hit; });
  },
  put: putUpload,
  alive: () => api.health().then(() => true, () => false),
  scan: () => api.startScan(),
  pause: ms => new Promise(done => {
    const end = () => { clearTimeout(timer); removeEventListener("online", end); done(); };
    const timer = setTimeout(end, ms);
    addEventListener("online", end);
  }),
});
document.addEventListener("visibilitychange", () => { if (document.hidden) uploader.hidden(); });

function useUploader() {
  useSyncExternalStore(uploader.subscribe, uploader.snapshot);
  return uploader;
}

export function UploadButton() {
  const { active } = useUploader(), input = useRef<HTMLInputElement>(null);
  return <>
    <Button variant="secondary" className="upload-button" disabled={active} aria-label={t.upload} title={t.upload} onClick={() => input.current?.click()}><Upload className="size-4" aria-hidden="true" /><span>{t.upload}</span></Button>
    <input ref={input} type="file" multiple accept={ACCEPT} hidden onChange={e => { const files = [...e.target.files ?? []]; e.target.value = ""; void uploader.start(files); }} />
  </>;
}

export function clearUploads() {
  if (uploader.active) uploader.cancel();
  uploader.clear();
}

const why = (code = "") => t[`up_${code}` as "up_other"] ?? t.up_other;

/** 排在主区域最下面，占自己的地方，不盖住照片、底部导航和大图。 */
export function UploadBar({ onScan }: { onScan(): void }) {
  const u = useUploader(), can = useCan(), { active, scans } = u;
  useEffect(() => {
    if (!scans) return;
    onScan();
    const again = setTimeout(onScan, 3000); // 扫描不一定马上开始，过一会儿再看一次
    return () => clearTimeout(again);
  }, [scans, onScan]);
  useEffect(() => {
    if (!active) return;
    const ask = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = t.uploadLeave; };
    addEventListener("beforeunload", ask);
    return () => removeEventListener("beforeunload", ask);
  }, [active]);
  if (u.phase === "idle") return null;

  const say = u.items.some(x => x.file.type.startsWith("video/")) ? t.items : t.count;
  const all = u.items.length, saved = u.count("saved"), exists = u.count("exists"), failed = u.items.filter(x => x.state === "failed"), { percent, where } = u;
  const current = Math.min(all, saved + exists + failed.length + 1);
  const summary = [u.cancelled && t.uploadStopped, saved > 0 && t.uploadSaved(say(saved)), exists > 0 && t.uploadExists(say(exists))].filter(Boolean).join(lang === "zh" ? "，" : ", ");
  return <section className="upload-bar" aria-label={t.uploadBar}>
    <div className="grow">
      {active
        ? <><p><span role="status">{u.phase === "offline" ? t.uploadOffline : ""}</span>{u.phase === "sending" && t.uploading(current.toLocaleString(), say(all), say(current))}<span className="soft num ml-2">{percent}%</span></p>
          <Progress value={percent} aria-label={t.uploadBar} className="mt-1.5 h-1" /></>
        : summary && <p role="status">{summary}</p>}
      {failed.length > 0 && <Popover>
        <PopoverTrigger asChild><Button variant="link" className="upload-failed h-auto p-0 text-[13px] font-normal text-destructive">{t.uploadFailed(say(failed.length))}</Button></PopoverTrigger>
        <PopoverContent align="start" side="top" sideOffset={12} className="w-[340px] max-w-[calc(100vw-20px)]">
          <ul className="upload-list">{failed.map((x, i) => <li key={i}><b className="path">{x.file.name}</b><span className="soft">{why(x.reason)}</span></li>)}</ul>
          {u.canRetry && can("upload") && <Button className="mt-3 w-full" onClick={() => void u.retry()}>{t.retry}</Button>}
        </PopoverContent>
      </Popover>}
      {!active && !failed.length && maybeConverted(u.items.map(x => x.file)) && <Popover>
        <PopoverTrigger asChild><Button variant="link" className="h-auto p-0 text-[13px] font-normal">{t.uploadHeic}</Button></PopoverTrigger>
        <PopoverContent align="start" side="top" sideOffset={40} className="w-[340px] max-w-[calc(100vw-20px)] text-sm leading-relaxed">{t.uploadHeicHow}</PopoverContent>
      </Popover>}
    </div>
    {!active && where && <Button size="sm" onClick={() => { go(folderUrl(where.folder, where.dir)); u.clear(); }}>{t.uploadShow}</Button>}
    {active
      ? <Button variant="secondary" size="sm" aria-label={t.uploadCancel} onClick={() => u.cancel()}>{t.cancel}</Button>
      : <Button variant="ghost" size="icon" className="size-9 rounded-full" aria-label={t.close} title={t.close} onClick={() => u.clear()}><X className="size-[18px]" /></Button>}
  </section>;
}

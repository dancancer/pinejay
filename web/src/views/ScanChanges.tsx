import { ArrowRight, FileQuestion, FolderSync, Image as ImageIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api } from "../api";
import { Dialog } from "../Dialog";
import { lang, t } from "../i18n";
import { go, useAsync } from "../lib/hooks";
import type { ScanCategory, ScanChangeKind, ScanCountBucket, ScanReportDetail, ScanReportItem, ScanReportSummary } from "../types";

const PAGE_SIZE = 100;

function formatWhen(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace("T", " ");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${t.monthDay(d)} ${hh}:${mm}`;
}

function summarizeReport(r: ScanReportSummary): string {
  const parts: string[] = [];
  if (r.counts.added.total > 0) parts.push(`${t.scanAdded} ${r.counts.added.total.toLocaleString(lang === "zh" ? "zh-CN" : "en")}`);
  if (r.counts.moved.total > 0) parts.push(`${t.scanMoved} ${r.counts.moved.total.toLocaleString(lang === "zh" ? "zh-CN" : "en")}`);
  if (r.counts.missing.total > 0) parts.push(`${t.scanMissing} ${r.counts.missing.total.toLocaleString(lang === "zh" ? "zh-CN" : "en")}`);
  return parts.join(lang === "zh" ? "、" : ", ");
}

function formatBreakdown(b: ScanCountBucket): string {
  const loc = lang === "zh" ? "zh-CN" : "en";
  const parts: string[] = [];
  if (b.raw > 0) parts.push(`${t.scanCatRaw} ${b.raw.toLocaleString(loc)}`);
  if (b.jpeg > 0) parts.push(`${t.scanCatJpeg} ${b.jpeg.toLocaleString(loc)}`);
  if (b.video > 0) parts.push(`${t.scanCatVideo} ${b.video.toLocaleString(loc)}`);
  return parts.join(" · ");
}

function categoryLabel(cat: ScanCategory): string {
  return cat === "raw" ? t.scanCatRaw : cat === "video" ? t.scanCatVideo : t.scanCatJpeg;
}

function firstNonEmptyTab(r: ScanReportSummary): ScanChangeKind {
  if (r.counts.missing.total > 0) return "missing";
  if (r.counts.moved.total > 0) return "moved";
  return "added";
}

function itemPath(folderName: string, relPath: string): string {
  return `${folderName}/${relPath}`;
}

export function ScanChanges({ refreshKey }: { refreshKey: string }) {
  const { data: reports, reload } = useAsync(api.scanReports, []);
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => { reload(); }, [refreshKey, reload]);

  if (!reports || !reports.length) return null;
  const latest = reports[0]!;
  return <>
    <div className="scan-changes-bar" role="region" aria-label={t.scanChangesTitle}>
      <span className="scan-changes-text num">{t.scanChangesLatest(formatWhen(latest.created_at), summarizeReport(latest))}</span>
      <Button ref={triggerRef} variant="link" className="h-auto p-0 font-normal shrink-0" onClick={() => setOpen(true)}>{t.scanChangesView}</Button>
    </div>
    {open && <ScanReportDialog reports={reports} onClose={() => setOpen(false)} returnFocus={triggerRef.current} />}
  </>;
}

function ScanReportDialog({ reports, onClose, returnFocus }: { reports: ScanReportSummary[]; onClose(): void; returnFocus?: HTMLElement | null }) {
  const [reportId, setReportId] = useState<number>(reports[0]!.id);
  const selected = reports.find(r => r.id === reportId) ?? reports[0]!;
  const [tab, setTab] = useState<ScanChangeKind>(() => firstNonEmptyTab(selected));
  const [detail, setDetail] = useState<ScanReportDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    api.scanReport(selected.id, tab, 0, PAGE_SIZE).then(
      res => { if (alive) { setDetail(res); setLoading(false); } },
      e => { if (alive) { setError((e as Error).message); setLoading(false); } },
    );
    return () => { alive = false; };
  }, [selected.id, tab]);

  const loadMore = () => {
    if (!detail || loading) return;
    setLoading(true);
    api.scanReport(selected.id, tab, detail.items.length, PAGE_SIZE).then(
      res => {
        setDetail(prev => prev && prev.id === res.id && prev.change === res.change
          ? { ...res, items: [...prev.items, ...res.items] }
          : res);
        setLoading(false);
      },
      e => { setError((e as Error).message); setLoading(false); },
    );
  };

  const switchReport = (id: number) => {
    setReportId(id);
    const next = reports.find(r => r.id === id);
    if (next) setTab(firstNonEmptyTab(next));
  };

  const openPhoto = (item: ScanReportItem) => {
    if (!item.photo_id) return;
    onClose();
    go(`/?photo=${item.photo_id}`);
  };

  const bucket = selected.counts[tab];
  const breakdown = formatBreakdown(bucket);
  const omitted = selected.omitted[tab] ?? 0;

  return <Dialog title={t.scanChangesTitle} onClose={onClose} wide returnFocus={returnFocus}>
    <div className="grid gap-3">
      {reports.length > 1 && (
        <NativeSelect aria-label={t.scanChangesHistory} className="w-full" value={String(selected.id)} onChange={e => switchReport(Number(e.target.value))}>
          {reports.map(r => (
            <NativeSelectOption key={r.id} value={String(r.id)}>
              {formatWhen(r.created_at)} · {summarizeReport(r)}
            </NativeSelectOption>
          ))}
        </NativeSelect>
      )}
      <ToggleGroup type="single" variant="segmented" value={tab} onValueChange={v => { if (v) setTab(v as ScanChangeKind); }} aria-label={t.scanChangesTitle} className="w-full">
        {(["added", "moved", "missing"] as const).map(k => (
          <ToggleGroupItem key={k} value={k} className="flex-1 num">
            {k === "added" ? t.scanAdded : k === "moved" ? t.scanMoved : t.scanMissing} ({selected.counts[k].total.toLocaleString(lang === "zh" ? "zh-CN" : "en")})
          </ToggleGroupItem>
        ))}
      </ToggleGroup>
      {breakdown && <p className="soft small num">{breakdown}</p>}
      <ErrorMsg>{error}</ErrorMsg>
      {tab === "added" && selected.initial && (!detail || detail.items.length === 0) && bucket.total > 0 && (
        <p className="soft small">{t.scanInitialNote}</p>
      )}
      {bucket.total === 0 && <p className="soft small">{t.scanCategoryEmpty}</p>}
      {!!detail?.items.length && (
        <ul className="scan-report-list">
          {detail.items.map((it, idx) => {
            const clickable = !!it.photo_id && (it.change === "added" || it.change === "moved");
            const sameFolder = it.from_folder_id === it.folder_id;
            const inner = <>
              <span className="scan-report-thumb" aria-hidden="true">
                {it.thumb_url
                  ? <img src={it.thumb_url} alt="" loading="lazy" />
                  : it.change === "missing" ? <FileQuestion className="size-4" /> : it.change === "moved" ? <FolderSync className="size-4" /> : <ImageIcon className="size-4" />}
              </span>
              <span className="grow min-w-0 grid gap-0.5 text-left">
                {it.change === "moved" ? (
                  <span className="path text-sm leading-snug flex flex-wrap items-center gap-1">
                    <span className="soft">{itemPath(it.from_folder_name ?? "", it.from_rel_path ?? "")}</span>
                    <ArrowRight className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                    <span>{sameFolder ? it.rel_path : itemPath(it.folder_name, it.rel_path)}</span>
                  </span>
                ) : (
                  <span className="path text-sm leading-snug">
                    {it.change === "missing" && <span className="soft">{t.scanOriginalLocation}</span>}
                    {itemPath(it.folder_name, it.rel_path)}
                  </span>
                )}
              </span>
              <Badge variant="secondary" className="shrink-0 font-normal">{categoryLabel(it.category)}</Badge>
            </>;
            return <li key={`${it.change}-${it.folder_id}-${it.rel_path}-${idx}`}>
              {clickable
                ? <button type="button" className="scan-report-row clickable" title={t.scanOpenPhoto} onClick={() => openPhoto(it)}>{inner}</button>
                : <div className="scan-report-row">{inner}</div>}
            </li>;
          })}
        </ul>
      )}
      {omitted > 0 && <p className="soft small num">{t.scanOmitted(omitted)}</p>}
      {detail && detail.items.length < detail.total_listed && (
        <div><Button variant="secondary" size="sm" disabled={loading} onClick={loadMore}>{t.scanLoadMore}</Button></div>
      )}
    </div>
    <DialogFooter className="mt-4"><Button onClick={onClose}>{t.done}</Button></DialogFooter>
  </Dialog>;
}

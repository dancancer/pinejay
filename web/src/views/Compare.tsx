import { Download, FolderOpen, FolderSearch, RefreshCw, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { Progress } from "@/components/ui/progress";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api, ApiError } from "../api";
import { lang, t } from "../i18n";
import { subpathOf } from "../lib/folders";
import { go, useAsync } from "../lib/hooks";
import { size } from "../lib/size";
import type { CompareGroup, CompareItem, CompareSideInput, CompareStatus, Folder } from "../types";
import { Browse } from "./Settings";

const PAGE_SIZE = 100;

interface PickedSide {
  folderId: number | null;
  dir: string;
  path: string;
  label: string;
}

function compareError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "compare_same_folder") return t.compareErrSame;
    if (e.code === "compare_nested_folders") return t.compareErrNested;
    if (e.code === "compare_busy") return t.compareErrBusy;
    if (e.code === "folder_not_found") return t.folderNotFound;
  }
  return (e as Error).message;
}

function toInput(s: PickedSide): CompareSideInput {
  return s.folderId ? { folder_id: s.folderId, dir: s.dir } : { path: s.path };
}

function fromJobSide(s?: { path: string; label: string; folder_id: number | null; dir: string }): PickedSide | null {
  return s ? { folderId: s.folder_id, dir: s.dir, path: s.path, label: s.label } : null;
}

export function Compare() {
  const { data: folders } = useAsync(api.folders, []);
  const [left, setLeft] = useState<PickedSide | null>(null);
  const [right, setRight] = useState<PickedSide | null>(null);
  const [picking, setPicking] = useState<{ side: "left" | "right"; mode: "any" | "sub"; folder?: Folder } | null>(null);
  const [job, setJob] = useState<CompareStatus | null>(null);
  const [error, setError] = useState("");
  const [group, setGroup] = useState<CompareGroup>("only_left");
  const [items, setItems] = useState<{ jobId: string; group: CompareGroup; total: number; list: CompareItem[] } | null>(null);
  const [loadingItems, setLoadingItems] = useState(false);
  const initSynced = useRef(false);

  const syncStatus = useCallback(async () => {
    try {
      const st = await api.compareStatus();
      setJob(st);
      if (!initSynced.current && st.status !== "idle") {
        initSynced.current = true;
        setLeft(cur => cur ?? fromJobSide(st.left));
        setRight(cur => cur ?? fromJobSide(st.right));
      }
      return st;
    } catch (e) {
      setError(compareError(e));
      return null;
    }
  }, []);

  useEffect(() => { void syncStatus(); }, [syncStatus]);

  const running = job?.status === "running";
  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => { void syncStatus(); }, 600);
    return () => clearInterval(id);
  }, [running, syncStatus]);

  // 比较完成时自动切到第一个有内容的分组
  const doneJobId = job?.status === "done" ? job.id ?? "" : "";
  useEffect(() => {
    if (!doneJobId || !job?.counts) return;
    const nextGroup: CompareGroup = job.counts.only_left > 0
      ? "only_left"
      : job.counts.only_right > 0
        ? "only_right"
        : job.counts.unreadable > 0
          ? "unreadable"
          : "only_left";
    setGroup(nextGroup);
  }, [doneJobId]);

  useEffect(() => {
    if (!doneJobId) { setItems(null); return; }
    let alive = true;
    setLoadingItems(true);
    api.compareItems(group, 0, PAGE_SIZE).then(
      res => { if (alive) { setItems({ jobId: res.id, group: res.group, total: res.total, list: res.items }); setLoadingItems(false); } },
      e => { if (alive) { setError(compareError(e)); setLoadingItems(false); } },
    );
    return () => { alive = false; };
  }, [doneJobId, group]);

  const loadMore = () => {
    if (!items || loadingItems) return;
    setLoadingItems(true);
    api.compareItems(group, items.list.length, PAGE_SIZE).then(
      res => {
        setItems(prev => prev && prev.jobId === res.id && prev.group === res.group
          ? { ...prev, total: res.total, list: [...prev.list, ...res.items] }
          : { jobId: res.id, group: res.group, total: res.total, list: res.items });
        setLoadingItems(false);
      },
      e => { setError(compareError(e)); setLoadingItems(false); },
    );
  };

  const setSide = (side: "left" | "right", value: PickedSide | null) => {
    setError("");
    if (side === "left") setLeft(value);
    else setRight(value);
  };

  const chooseLibraryFolder = (side: "left" | "right", rawId: string) => {
    if (!rawId) { setSide(side, null); return; }
    const f = folders?.find(x => x.id === Number(rawId));
    if (!f || !f.path) return;
    setSide(side, { folderId: f.id, dir: "", path: f.path, label: f.name || f.path });
  };

  const openAnyPicker = async (side: "left" | "right") => {
    setError("");
    if (!window.pinejayDesktop) { setPicking({ side, mode: "any" }); return; }
    const picked = await window.pinejayDesktop.chooseFolder();
    if (picked) {
      const name = picked.replace(/[\\/]+$/, "").split(/[\\/]/).at(-1) || picked;
      setSide(side, { folderId: null, dir: "", path: picked, label: name });
    }
  };

  const openSubPicker = (side: "left" | "right", current: PickedSide) => {
    const f = folders?.find(x => x.id === current.folderId);
    if (!f?.path) return;
    setError("");
    setPicking({ side, mode: "sub", folder: f });
  };

  const onBrowseChoose = (chosenPath: string) => {
    if (!picking) return;
    if (picking.mode === "sub" && picking.folder?.path) {
      const rel = subpathOf(picking.folder.path, chosenPath) ?? "";
      const base = picking.folder.name || picking.folder.path;
      setSide(picking.side, { folderId: picking.folder.id, dir: rel, path: chosenPath, label: rel ? `${base}/${rel}` : base });
    } else {
      const name = chosenPath.replace(/[\\/]+$/, "").split(/[\\/]/).at(-1) || chosenPath;
      setSide(picking.side, { folderId: null, dir: "", path: chosenPath, label: name });
    }
    setPicking(null);
  };

  const startCompare = async () => {
    if (!left || !right) return;
    setError("");
    try {
      const st = await api.startCompare(toInput(left), toInput(right));
      setJob(st);
    } catch (e) {
      setError(compareError(e));
    }
  };

  const cancelCompare = async () => {
    try {
      const st = await api.cancelCompare();
      setJob(st);
    } catch (e) {
      setError(compareError(e));
    }
  };

  const counts = job?.counts;
  const loc = lang === "zh" ? "zh-CN" : "en";
  const pct = job?.progress?.hash_total ? Math.min(100, Math.round((job.progress.hash_done / job.progress.hash_total) * 100)) : 0;

  return <div className="page narrow">
    <header className="title">
      <h1>{t.compareTitle}</h1>
      <Button variant="secondary" className="ml-auto" onClick={() => go("/settings")}>{t.back}</Button>
    </header>
    <p className="soft">{t.compareHint}</p>

    <div className="compare-grid">
      {(["left", "right"] as const).map(side => {
        const cur = side === "left" ? left : right;
        const title = side === "left" ? t.compareLeft : t.compareRight;
        const selectId = `compare-${side}`;
        return <section key={side} className="compare-card" aria-label={title}>
          <Label htmlFor={selectId} className="text-[15px] font-semibold">{title}</Label>
          <NativeSelect id={selectId} className="w-full" disabled={running} value={cur?.folderId ? String(cur.folderId) : ""} onChange={e => chooseLibraryFolder(side, e.target.value)}>
            <NativeSelectOption value="">{t.comparePickLibrary}</NativeSelectOption>
            {folders?.map(f => <NativeSelectOption key={f.id} value={String(f.id)}>{f.name || f.path}</NativeSelectOption>)}
          </NativeSelect>
          <div className="flex flex-wrap gap-2">
            {cur?.folderId && (
              <Button variant="secondary" size="sm" disabled={running} onClick={() => openSubPicker(side, cur)}>
                <FolderSearch className="size-4" />{t.comparePickSub}
              </Button>
            )}
            <Button variant="secondary" size="sm" disabled={running} onClick={() => void openAnyPicker(side)}>
              <FolderOpen className="size-4" />{t.comparePickOther}
            </Button>
            {cur?.folderId && cur.dir && (
              <Button variant="ghost" size="sm" disabled={running} onClick={() => chooseLibraryFolder(side, String(cur.folderId))}>
                <X className="size-3.5" />{t.compareClearSub}
              </Button>
            )}
          </div>
          {cur ? <p className="here-path path num">{cur.path}</p> : <p className="soft small">{t.compareNotPicked}</p>}
        </section>;
      })}
    </div>

    <div className="acts">
      <Button disabled={running || !left || !right} onClick={() => void startCompare()}>
        <RefreshCw className={running ? "size-4 animate-spin" : "size-4"} />{t.compareStart}
      </Button>
      {running && <Button variant="secondary" onClick={() => void cancelCompare()}>{t.cancel}</Button>}
    </div>
    <ErrorMsg>{error || (job?.status === "error" ? job.error ?? "" : "")}</ErrorMsg>

    {running && job?.progress && (
      <div className="compare-progress" role="status">
        <p className="num">
          {job.stage === "walking"
            ? t.compareWalking(job.progress.scanned_left, job.progress.scanned_right)
            : t.compareHashing(job.progress.hash_done, job.progress.hash_total, job.progress.reused)}
        </p>
        {job.stage === "comparing" && job.progress.hash_total > 0 && <Progress value={pct} aria-label={t.compareTitle} className="h-1.5" />}
      </div>
    )}

    {job?.status === "cancelled" && <p className="soft mt-4">{t.compareCancelled}</p>}

    {job?.status === "done" && counts && (
      <section className="compare-result" aria-label={t.compareResultTitle}>
        <div className="compare-summary">
          <div className="grid gap-1">
            {counts.only_left === 0 && counts.only_right === 0 && counts.unreadable === 0 ? (
              <p className="font-medium">{t.compareNoMissing}</p>
            ) : <>
              {counts.only_left > 0 && <p className="font-medium num">{t.compareMissingRight(counts.only_left)}</p>}
              {counts.only_right > 0 && <p className="font-medium num">{t.compareMissingLeft(counts.only_right)}</p>}
            </>}
            {counts.different_path > 0 && <p className="soft small num">{t.compareDiffPath(counts.different_path)}</p>}
            {counts.unreadable > 0 && <p className="note num">{t.compareUnreadableWarn(counts.unreadable)}</p>}
            <p className="soft small">{t.compareSamplingNote}</p>
          </div>
          <Button variant="secondary" size="sm" asChild className="shrink-0 self-start">
            <a href="/api/v1/folders/compare/csv" download="folder-compare.csv">
              <Download className="size-4" />{t.compareDownloadCsv}
            </a>
          </Button>
        </div>

        {(counts.only_left > 0 || counts.only_right > 0 || counts.unreadable > 0) && <>
          <ToggleGroup type="single" variant="segmented" value={group} onValueChange={v => { if (v) setGroup(v as CompareGroup); }} aria-label={t.compareResultTitle} className="w-full max-w-xl mt-4">
            <ToggleGroupItem value="only_left" className="flex-1 num">{t.compareTabOnlyLeft} ({counts.only_left.toLocaleString(loc)})</ToggleGroupItem>
            <ToggleGroupItem value="only_right" className="flex-1 num">{t.compareTabOnlyRight} ({counts.only_right.toLocaleString(loc)})</ToggleGroupItem>
            {counts.unreadable > 0 && <ToggleGroupItem value="unreadable" className="flex-1 num">{t.compareTabUnreadable} ({counts.unreadable.toLocaleString(loc)})</ToggleGroupItem>}
          </ToggleGroup>

          {items && items.list.length > 0 ? (
            <ul className="lines mt-3">
              {items.list.map((it, i) => (
                <li key={`${it.side ?? ""}-${it.rel_path}-${i}`}>
                  <div className="grow min-w-0">
                    <span className="path text-sm">{it.rel_path}</span>
                    {it.reason && <span className="note">{it.reason}</span>}
                  </div>
                  {it.side && <Badge variant="secondary" className="shrink-0 font-normal">{it.side === "left" ? t.compareSideLeft : t.compareSideRight}</Badge>}
                  {typeof it.size === "number" && <span className="soft small num shrink-0">{size(it.size)}</span>}
                </li>
              ))}
            </ul>
          ) : (
            <p className="soft small mt-3">{t.compareGroupEmpty}</p>
          )}
          {items && items.list.length < items.total && (
            <div className="acts"><Button variant="secondary" size="sm" disabled={loadingItems} onClick={loadMore}>{t.scanLoadMore}</Button></div>
          )}
        </>}
      </section>
    )}

    {picking && (
      <Browse
        title={picking.mode === "sub" ? t.comparePickSub : (picking.side === "left" ? t.compareLeft : t.compareRight)}
        initialPath={picking.mode === "sub" ? picking.folder?.path : (picking.side === "left" ? left?.path : right?.path)}
        root={picking.mode === "sub" ? picking.folder?.path : undefined}
        onChoose={onBrowseChoose}
        onClose={() => setPicking(null)}
        error=""
      />
    )}
  </div>;
}

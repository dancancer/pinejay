import { ChevronDown, ChevronRight, Play } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api";
import { lang, t } from "../i18n";
import { duration } from "../lib/size";
import { readStorage, writeStorage } from "../lib/theme";
import type { MemoriesData, Photo, Scan } from "../types";

const USE_SMALL = typeof matchMedia === "function" && matchMedia("(max-width: 760px) and (orientation: portrait)").matches;
const CACHE = new Map<string, MemoriesData>();

/** 取打开网页这台设备的本地日期（YYYY-MM-DD），不交给服务端时区猜测。 */
export function localDateStr(d = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

interface Props {
  scan: Scan | null;
  readonly?: boolean;
  onLoaded?(photos: Photo[]): void;
  onOpen(id: number, photos: Photo[]): void;
}

export function MemoriesStrip({ scan, readonly, onLoaded, onOpen }: Props) {
  const today = localDateStr();
  const finished = scan?.last_finished?.at ?? "";
  const cacheKey = `${today}\0${finished}\0${readonly ? 1 : 0}`;
  const [data, setData] = useState<MemoriesData | null>(() => CACHE.get(cacheKey) ?? null);
  const [collapsed, setCollapsed] = useState(() => readStorage("memories") === "off");

  useEffect(() => {
    const cached = CACHE.get(cacheKey);
    if (cached) {
      setData(cached);
      onLoaded?.(cached.items.map(x => x.photo));
    }
    const stop = new AbortController();
    api.memories(today, stop.signal).then(
      res => {
        if (stop.signal.aborted) return;
        CACHE.set(cacheKey, res);
        if (CACHE.size > 8) CACHE.delete(CACHE.keys().next().value!);
        setData(res);
        onLoaded?.(res.items.map(x => x.photo));
      },
      () => { /* 拉不到时静默不占位置，不影响照片墙 */ },
    );
    return () => stop.abort();
  }, [today, cacheKey, onLoaded]);

  if (!data || !data.items.length) return null;

  const heading = data.mode === "nearby" ? t.memoriesNearby : t.memoriesToday;
  const photos = data.items.map(x => x.photo);
  const hasVideos = photos.some(p => !!p.video);
  const countText = hasVideos ? t.items(photos.length) : t.count(photos.length);
  const toggle = () => {
    setCollapsed(v => {
      const next = !v;
      writeStorage("memories", next ? "off" : "on");
      return next;
    });
  };

  if (collapsed) {
    return (
      <section className="memories collapsed" aria-label={heading}>
        <button type="button" className="memories-bar" aria-expanded="false" onClick={toggle}>
          <ChevronRight size={15} aria-hidden="true" />
          <span>{heading}</span>
          <span className="num">· {countText}</span>
        </button>
      </section>
    );
  }

  return (
    <section className="memories" aria-label={heading}>
      <div className="memories-head">
        <h2 className="memories-title">{heading}</h2>
        <button type="button" className="memories-toggle" aria-expanded="true" onClick={toggle}>
          <span>{t.memoriesHide}</span>
          <ChevronDown size={14} aria-hidden="true" />
        </button>
      </div>
      <div className="memories-row" role="list">
        {data.items.map(item => {
          const p = item.photo;
          const src = USE_SMALL ? (p.small_url ?? p.thumb_url) : (p.thumb_url ?? p.small_url);
          const ago = t.yearsAgo(item.years_ago);
          const dur = p.video ? duration(p.video.duration) : "";
          const label = [ago, p.place_name, p.video && (dur ? `${t.video} ${dur}` : t.video)].filter(Boolean).join(lang === "en" ? ", " : "，");
          return (
            <button key={p.id} type="button" role="listitem" className="memory-card" aria-label={label} onClick={() => onOpen(p.id, photos)}>
              <span className="memory-thumb" style={p.color ? { backgroundColor: p.color } : undefined}>
                {src && <img src={src} alt="" decoding="async" draggable={false} />}
                {p.video && (dur
                  ? <span className="many dur" aria-hidden="true"><Play size={10} fill="currentColor" />{dur}</span>
                  : <span className="many vmark" aria-hidden="true"><Play size={10} fill="currentColor" /></span>)}
              </span>
              <span className="memory-meta">
                <b>{ago}</b>
                <span title={p.place_name ?? undefined}>{[t.monthDay(new Date(p.taken.at)), p.place_name].filter(Boolean).join(" · ")}</span>
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

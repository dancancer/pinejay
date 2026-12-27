import { Play } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { lang, t } from "../i18n";
import { readHistoryView, saveHistoryView, setParams, type WallAnchor } from "../lib/hooks";
import { duration } from "../lib/size";
import type { PhotoSource, Section } from "../lib/source";
import { yearHue } from "../lib/theme";
import { useLookSpec } from "../looks";
import type { Highlight, Zoom } from "../types";

const MONTHS = Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, "0"));
const day = (s: string) => new Date(`${s.slice(0, 10)}T12:00`);

function Thumb({ p }: { p?: Highlight }) {
  const dur = p?.video ? duration(p.video.duration) : "";
  return <span className="memory-thumb" style={p?.color ? { backgroundColor: p.color } : undefined}>
    {p?.small_url && <img src={p.small_url} alt="" loading="lazy" decoding="async" draggable={false} />}
    {p?.video && <span className={dur ? "many dur" : "many vmark"} aria-hidden="true"><Play size={10} fill="currentColor" />{dur}</span>}
  </span>;
}

function YearBlock({ year, months }: { year: string; months: Section[] }) {
  return <section data-key={year} data-hue={yearHue(year) ?? undefined}>
    <h2><span className="ov-year digits">{year}</span><span className="soft num">{t.count(months.reduce((n, s) => n + s.count, 0))}</span></h2>
    <div className="ov-grid"><ol>{MONTHS.map(m => {
      const s = months.find(x => x.key.endsWith(m)), name = t.monthShort(day(`${year}-${m}-01`));
      if (!s) return <li key={m} className="blank" aria-hidden="true"><Thumb /><span className="ov-month"><b className="digits">{name}</b></span></li>;
      return <li key={m}><button type="button" aria-label={t.monthCount(t.month(year, m), s.count)} onClick={() => setParams({ by: "month", photo: null }, false, { month: s.key })}>
        <Thumb p={s.picks?.[0]} /><span className="ov-month"><b className="digits">{name}</b><span className="soft num">{s.count.toLocaleString()}</span></span>
      </button></li>;
    })}</ol></div>
  </section>;
}

function MonthBlock({ s, onOpen }: { s: Section; onOpen(p: Highlight): void }) {
  const year = s.key.slice(0, 4);
  const name = [<span key="y" className="ov-year digits">{year}{lang === "zh" && <span className="ov-nian">年</span>}</span>, <span key="m" className="ov-name digits">{t.monthShort(day(`${s.key}-01`))}</span>];
  return <section data-key={s.key} data-hue={yearHue(year) ?? undefined}>
    <h2><span className="sr">{t.month(year, s.key.slice(5))}</span><span className="ov-title" aria-hidden="true">{lang === "zh" ? name : name.reverse()}</span><span className="soft num">{t.count(s.count)}</span></h2>
    <div className="ov-grid"><ol>{s.picks?.map(p => {
      const d = day(p.taken_at);
      return <li key={p.id}><button type="button" aria-label={[t.day(d), p.video && t.video].filter(Boolean).join(lang === "en" ? ", " : "，")} onClick={() => onOpen(p)}>
        <Thumb p={p} /><span className="ov-day num" aria-hidden="true">{t.dayNo(d.getDate())}</span>
      </button></li>;
    })}</ol></div>
  </section>;
}

/** 拉远了看：一年十二格，或一个月十来张代表照片。图片滚到附近才取，格子大小事先定好，不会跳。 */
export function Overview({ source, by, label, onYearChange }: { source: PhotoSource; by: Zoom; label: string; onYearChange?(year: string | null): void }) {
  const spec = useLookSpec(), box = useRef<HTMLDivElement>(null), stay = useRef(-9);
  const [current, setCurrent] = useState(source.sections[0]?.key ?? "");
  const scroller = () => box.current!.closest<HTMLElement>("[data-scroll]")!;
  const jump = useCallback((key: string) => {
    const hit = ([...box.current!.children] as HTMLElement[]).find(el => key.startsWith(el.dataset.key!));
    if (!hit) return;
    hit.scrollIntoView({ block: "start" });
    // 最后几段滚不到顶上，点了哪段就先亮着哪段，直到用户自己滚动
    stay.current = scroller().scrollTop;
    setCurrent(hit.dataset.key!);
    return hit;
  }, []);

  const body = useMemo(() => {
    if (by === "month") return source.sections.map(s => <MonthBlock key={s.key} s={s} onOpen={p => {
      // 停在屏幕上方三分之一处，当天的日期标题多半也看得见
      const wall: WallAnchor = { key: s.key, photo: -1, photoId: p.id, offset: -Math.round(scroller().clientHeight * 0.3) };
      setParams({ by: null, photo: null }, false, { wall });
    }} />);
    const years = new Map<string, Section[]>();
    for (const s of source.sections) years.set(s.key.slice(0, 4), [...(years.get(s.key.slice(0, 4)) ?? []), s]);
    return [...years].map(([y, months]) => <YearBlock key={y} year={y} months={months} />);
    // 内容变化由 version 反映
  }, [source, source.version, by]);

  useLayoutEffect(() => {
    // 月里能有两百多段、一万多个元素，屏幕外的不画才滚得顺；先量好真实高度替它们占位，跳转和后退才停得准
    const el = box.current!;
    let width = 0;
    const fit = () => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      el.classList.remove("lazy");
      const all = [...el.children] as HTMLElement[], heights = all.map(x => x.getBoundingClientRect().height);
      all.forEach((x, i) => { x.style.containIntrinsicHeight = `${heights[i]}px`; });
      el.classList.add("lazy");
    };
    fit();
    const watch = new ResizeObserver(fit);
    watch.observe(el);
    return () => watch.disconnect();
  }, [body]);

  useLayoutEffect(() => {
    // 从年里点进来时停在那个月；只用一次，之后刷新和后退按滚动位置恢复
    const month = readHistoryView<string>("month");
    if (!month) return;
    saveHistoryView({ month: null });
    jump(month)?.querySelector("button")?.focus({ preventScroll: true });
  }, [jump]);

  useEffect(() => {
    const sc = scroller();
    let frame = 0;
    const mark = () => {
      if (Math.abs(sc.scrollTop - stay.current) < 2) return;
      // 滚离落点就作废，否则以后滚回这个位置时高亮会卡在旧年份
      stay.current = -9;
      const all = [...box.current!.children] as HTMLElement[], line = sc.getBoundingClientRect().top + 60;
      const end = sc.scrollTop > 0 && sc.scrollTop + sc.clientHeight >= sc.scrollHeight - 2;
      setCurrent((end ? all.at(-1) : all.findLast(el => el.getBoundingClientRect().top <= line) ?? all[0])?.dataset.key ?? "");
    };
    const onScroll = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(mark); };
    mark();
    sc.addEventListener("scroll", onScroll, { passive: true });
    return () => { cancelAnimationFrame(frame); sc.removeEventListener("scroll", onScroll); };
  }, [source]);

  const year = current.slice(0, 4) || null;
  useEffect(() => { onYearChange?.(year); }, [year, onYearChange]);
  useEffect(() => () => onYearChange?.(null), [onYearChange]);

  const Years = spec.Years;
  return <>
    <div ref={box} className={`overview by-${by}`} role="group" aria-label={label}>{body}</div>
    <Years sections={source.sections} current={current} jump={jump} />
  </>;
}

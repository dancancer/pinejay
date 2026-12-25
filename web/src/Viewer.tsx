import { Images, Aperture, CalendarDays, ChevronLeft, ChevronRight, File, Info, MapPin, SlidersHorizontal, Star, UsersRound, X, Copy } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Separator } from "@/components/ui/separator";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { api } from "./api";
import { lang, t } from "./i18n";
import { go } from "./lib/hooks";
import { size } from "./lib/size";
import type { PhotoSource } from "./lib/source";
import { readStorage, writeStorage } from "./lib/theme";
import type { ClockScope, AdjustField, Photo, PhotoDetail } from "./types";

const place = (p: PhotoDetail["place"]) => { if (!p) return ""; const names = [...new Set([p.country, p.province, p.city].filter(Boolean))]; return lang === "en" ? names.reverse().join(", ") : names.join(" "); };
/** 库里一律用 / 分隔；Windows 的文件夹（C:\\… 或 \\\\NAS\\…）显示成那边习惯的 \\。 */
const asPath = (p: string) => /^([a-z]:|\\\\)/i.test(p) ? p.replace(/\//g, "\\") : p;
const shutter = (s: number) => s >= 0.4 ? `${+s.toFixed(1)}s` : `1/${Math.round(1 / s)}s`;

const signed = (n: number) => (n > 0 ? "+" : "−") + Math.abs(n);
const amount = (field: AdjustField, v: number) => field === "temperature" ? `${v}K` : field === "exposure" ? `${signed(v)} EV` : signed(field === "tint" ? v : Math.round(v * 100));

// 大图内再开弹窗或下拉时，把 Esc、方向键和焦点留给浮层本身
const OVERLAY_SEL = '[data-slot="dialog-content"],[data-slot="alert-dialog-content"],[data-slot="popover-content"],[data-slot="dropdown-menu-content"],[data-slot="select-content"]';

interface Props { id: number; source: PhotoSource; onMove(id: number): void; onClose(): void; onStar(p: { id: number; starred: boolean }): void }

export function Viewer({ id, source, onMove, onClose, onStar }: Props) {
  const box = useRef<HTMLDivElement>(null), from = useRef(document.activeElement as HTMLElement | null);
  const [detail, setDetail] = useState<PhotoDetail | null>(null), [failed, setFailed] = useState(false);
  const [showInfo, setInfo] = useState(() => readStorage("info") !== "off" && innerWidth > 900);
  const [ends, setEnds] = useState({ prev: true, next: true });
  const listed: Photo | undefined = source.find(id);
  const p = detail?.id === id ? detail : null, kept = detail?.similar.burst.find(x => x.id === id);
  // 在一叠里换着看时，新的详情到之前先用手上这份，底部那排不闪
  const burst = (p || kept) && detail ? detail.similar.burst : [], shown = p ?? listed ?? kept;
  // 连拍里没列在外面的那几张，前后翻页从这一叠的封面算起
  const anchor = listed ? id : burst.length && detail?.similar.burst_cover || id;

  useEffect(() => {
    const stop = new AbortController();
    setFailed(false);
    api.photo(id, stop.signal).then(setDetail, () => { if (!stop.signal.aborted) setFailed(true); });
    return () => stop.abort();
  }, [id]);
  // 提前取好前后两张，翻页不等
  useEffect(() => {
    let live = true;
    void Promise.all([source.neighbour(anchor, -1), source.neighbour(anchor, 1)]).then(([a, b]) => {
      if (!live) return;
      setEnds({ prev: !!a, next: !!b });
      for (const n of [b, a]) if (n?.preview_url) new Image().src = n.preview_url;
    });
    return () => { live = false; };
  }, [anchor, source, source.version]);
  const move = async (step: 1 | -1) => { const n = await source.neighbour(anchor, step); if (n) onMove(n.id); };
  const star = () => { if (!shown) return; setDetail(d => d && { ...d, starred: !shown.starred }); onStar({ id, starred: shown.starred }); };

  const act = useRef({ move, star, onClose });
  act.current = { move, star, onClose };
  useEffect(() => {
    const back = from.current;
    box.current?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.defaultPrevented || document.querySelector(OVERLAY_SEL)) return;
      if ((e.target as HTMLElement).closest('input,textarea,select,dialog,[role="radiogroup"],[role="combobox"],[role="listbox"],[role="menu"]') || e.metaKey || e.ctrlKey || e.altKey) return;
      const a = act.current;
      if (e.key === "Escape") a.onClose();
      else if (e.key === "ArrowLeft") void a.move(-1);
      else if (e.key === "ArrowRight") void a.move(1);
      else if (e.key.toLowerCase() === "s") a.star();
      else if (e.key.toLowerCase() === "i") setInfo(v => !v);
      else if (e.key === "Tab") {
        const f = [...box.current!.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),select:not(:disabled),a[href],[tabindex="0"]')], i = f.indexOf(document.activeElement as HTMLElement);
        if (e.shiftKey ? i <= 0 : i === f.length - 1) { e.preventDefault(); f[e.shiftKey ? f.length - 1 : 0]?.focus(); }
        return;
      } else return;
      e.preventDefault();
    };
    addEventListener("keydown", key);
    return () => { removeEventListener("keydown", key); back?.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => { writeStorage("info", showInfo ? "on" : "off"); }, [showInfo]);

  // 手机上左右滑动翻页、下滑返回
  const touch = useRef<{ x: number; y: number } | null>(null);
  const end = (x: number, y: number) => {
    const s = touch.current; touch.current = null;
    if (!s) return;
    const dx = x - s.x, dy = y - s.y;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) void move(dx < 0 ? 1 : -1);
    else if (dy > 90 && dy > Math.abs(dx) * 1.5) onClose();
  };

  return <div ref={box} className={showInfo ? "viewer with-info" : "viewer"} role="dialog" aria-modal="true" aria-label={t.photos} tabIndex={-1}>
    <div className={burst.length ? "stage has-strip" : "stage"} onTouchStart={e => { const c = e.touches[0]!; touch.current = e.touches.length === 1 ? { x: c.clientX, y: c.clientY } : null; }} onTouchEnd={e => { const c = e.changedTouches[0]!; end(c.clientX, c.clientY); }}>
      <div className="vbar">
        <Tooltip><TooltipTrigger asChild>
          <Button variant="ghost" size="icon" className="size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15" aria-label={t.back} onClick={onClose}><X className="size-6" /></Button>
        </TooltipTrigger><TooltipContent>{t.back}</TooltipContent></Tooltip>
        <span className="grow" />
        <Tooltip><TooltipTrigger asChild>
          <Button variant="ghost" size="icon" className="star size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15" aria-label={shown?.starred ? t.unstar : t.star} aria-pressed={!!shown?.starred} onClick={star}><Star className="size-6" /></Button>
        </TooltipTrigger><TooltipContent>{`${shown?.starred ? t.unstar : t.star}  S`}</TooltipContent></Tooltip>
        <Tooltip><TooltipTrigger asChild>
          <Button variant="ghost" size="icon" className="size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15 aria-pressed:bg-white/20" aria-label={t.info} aria-pressed={showInfo} onClick={() => setInfo(v => !v)}><Info className="size-6" /></Button>
        </TooltipTrigger><TooltipContent>{`${t.info}  I`}</TooltipContent></Tooltip>
      </div>
      {shown?.preview_url
        ? <img key={shown.preview_url} src={shown.preview_url} alt={listed?.description ?? p?.description?.text ?? ""} style={shown.thumb_url ? { backgroundImage: `url("${shown.thumb_url}")` } : undefined} width={shown.width ?? undefined} height={shown.height ?? undefined} draggable={false} />
        : <p className="soft">{failed ? t.loadFailed : t.noPreview}</p>}
      <Button variant="ghost" size="icon" className="turn left size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15 disabled:opacity-0 max-[760px]:hidden" aria-label={t.previous} disabled={!ends.prev} onClick={() => void move(-1)}><ChevronLeft className="size-[30px]" /></Button>
      <Button variant="ghost" size="icon" className="turn right size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15 disabled:opacity-0 max-[760px]:hidden" aria-label={t.next} disabled={!ends.next} onClick={() => void move(1)}><ChevronRight className="size-[30px]" /></Button>
      {burst.length > 0 && <Strip burst={burst} start={detail!.similar.burst_start} total={detail!.similar.burst_total} id={id} onMove={onMove} />}
    </div>
    {showInfo && <aside className="details" aria-label={t.info}>{p && <Details p={p} onChange={d => { setDetail(d); source.patch([d.id], { taken: d.taken, adjusted: d.adjusted, thumb_url: d.thumb_url, preview_url: d.preview_url, width: d.width, height: d.height }); }} />}</aside>}
  </div>;
}

function Strip({ burst, start, total, id, onMove }: { burst: Photo[]; start: number; total: number; id: number; onMove(id: number): void }) {
  const now = useRef<HTMLButtonElement>(null);
  useEffect(() => { now.current?.scrollIntoView({ inline: "center", block: "nearest" }); }, [id, start]); // 新版 Chrome 会返回 Promise，不能当清理函数交出去
  return <div className="strip" role="group" aria-label={t.burstAll} onTouchStart={e => e.stopPropagation()}>{burst.map((x, i) => <button key={x.id} ref={x.id === id ? now : undefined} aria-label={t.burstNth(start + i + 1, total)} aria-pressed={x.id === id} onClick={() => onMove(x.id)}>
    {x.thumb_url && <img src={x.thumb_url} alt="" loading="lazy" draggable={false} />}{x.starred && <Star size={12} />}</button>)}</div>;
}

const SEG_CLASS = "mt-2 rounded-[10px] bg-secondary p-[3px] gap-0.5";
const SEG_ITEM = "h-[30px] !rounded-[7px] px-3.5 text-sm font-normal text-muted-foreground hover:bg-transparent hover:text-foreground data-[state=on]:bg-background data-[state=on]:text-foreground data-[state=on]:font-medium data-[state=on]:shadow-xs";

function Details({ p, onChange }: { p: PhotoDetail; onChange(d: PhotoDetail): void }) {
  const [editing, edit] = useState(false), [value, set] = useState(""), [error, fail] = useState(""), [adjustError, failAdjust] = useState("");
  const d = new Date(p.taken.at), c = p.camera, where = place(p.place), noTime = p.taken.source === "folder";
  const [scopes, offer] = useState<ClockScope[]>([]), [scope, pick] = useState("");
  const begin = () => { set(p.taken.at.slice(0, 19)); pick(""); offer([]); edit(true); void api.clockScopes(p.id).then(offer, () => undefined); };
  const save = async (taken_at: string | null) => { try { onChange(taken_at && scope ? await api.fixClock(p.id, taken_at, scope) : await api.edit(p.id, { taken_at })); edit(false); fail(""); } catch (e) { fail((e as Error).message); } };
  const keep = async (keep_original: boolean) => { try { onChange(await api.edit(p.id, { keep_original })); failAdjust(""); } catch (e) { failAdjust((e as Error).message); } };
  const shot = c && [c.focal_mm && `${+c.focal_mm.toFixed(1)}mm`, c.fnumber && `f/${c.fnumber}`, c.exposure_s && shutter(c.exposure_s), c.iso && `ISO ${c.iso}`].filter(Boolean).join("   ");
  const main = p.files[0];
  return <>
    <header><CalendarDays size={18} /><div>
      <h2>{t.day(d)}</h2><p className="soft">{t.weekday(d)}{!noTime && ` ${p.taken.at.slice(11, 16)}`}{p.taken.inferred && <Badge variant="outline" className="ml-2 border-dashed border-guess text-guess bg-transparent font-normal">{t.guessedTime}</Badge>}</p>
      {editing ? <form onSubmit={e => { e.preventDefault(); void save(value); }}>
        <Input type="datetime-local" step="1" required aria-label={t.fixTime} value={value} onChange={e => set(e.target.value)} autoFocus />
        {scopes.length > 0 && <fieldset className="mt-3"><legend className="mb-2 text-sm text-muted-foreground">{t.clockScope}</legend>
          <RadioGroup value={scope} onValueChange={pick} className="gap-2">
            {[{ scope: "", photos: 1 }, ...scopes].map(s => {
              const rid = `scope-${s.scope || "one"}`;
              return <div key={s.scope} className="flex items-center gap-2.5 min-h-[30px]">
                <RadioGroupItem value={s.scope} id={rid} />
                <Label htmlFor={rid} className="text-[15px] font-normal cursor-pointer">{s.scope ? t[`scope_${s.scope as ClockScope["scope"]}`](s.photos) : t.scope_one}</Label>
              </div>;
            })}
          </RadioGroup></fieldset>}
        <div className="acts"><Button type="submit">{t.save}</Button><Button type="button" variant="secondary" onClick={() => edit(false)}>{t.cancel}</Button></div>{error && <p className="err" role="alert">{error}</p>}</form>
        : <p className="mt-1"><Button variant="link" className="h-auto p-0 mr-3.5 text-sm font-normal" onClick={begin}>{t.fixTime}</Button>{p.taken.source === "manual" && <Button variant="link" className="h-auto p-0 text-sm font-normal" onClick={() => void save(null)}>{t.undoFix}</Button>}</p>}
      {p.taken.source === "clock" && !editing && <p className="soft small">{t.clockByRule}</p>}
    </div></header>
    <section><MapPin size={18} /><div>{where ? <p>{where}{(p.place!.inferred || p.place!.name_inferred) && <Badge variant="outline" className="ml-2 border-dashed border-guess text-guess bg-transparent font-normal">{t.guessedPlace}</Badge>}</p> : p.place?.lat != null ? <p className="num">{p.place.lat.toFixed(4)}, {p.place.lon!.toFixed(4)}</p> : <p className="soft">{t.noPlace}</p>}</div></section>
    {p.people.length > 0 && <section><UsersRound size={18} /><div><p className="chips">{p.people.map(x => <Button key={x.id} variant="link" className="h-auto p-0 text-sm font-normal" onClick={() => go(`/people/${x.id}`)}>{x.name ?? t.whoIsThis}</Button>)}</p></div></section>}
    {c?.name && <section><Aperture size={18} /><div><p>{c.name}</p>{c.lens && <p className="soft">{c.lens}</p>}{shot && <p className="soft num shot">{shot}</p>}</div></section>}
    {main && <section><File size={18} /><div><p className="path">{main.rel_path.split("/").at(-1)}</p><p className="soft path">{asPath([p.folder.path, p.folder.dir].filter(Boolean).join("/"))}</p>
      <p className="soft num">{[c?.width && c.height && `${c.width} × ${c.height}`, size(main.size)].filter(Boolean).join("，")}</p></div></section>}
    {p.copies.length > 0 && <section><Copy size={18} /><div><p>{t.copiesAlso(p.copies.length)}</p>{p.copies.slice(0, 5).map(c => <p key={c.photo_id} className="soft path">{asPath(`${c.path}/${c.name}`)}</p>)}</div></section>}
    {p.similar.small.length > 0 && <section><Images size={18} /><div><p>{t.smallAlso(p.similar.small.length)}</p>{p.similar.small.slice(0, 5).map(c => <p key={c.photo_id} className="soft path">{asPath(`${c.path}/${c.name}`)}</p>)}</div></section>}
    {p.adjustment && <section><SlidersHorizontal size={18} /><div><p>{t.autoAdjust}</p>
      <p className="soft num">{p.adjustment.changes.map(x => `${t[`adj_${x.field}`]} ${amount(x.field, x.value)}`).join("，")}</p>
      <ToggleGroup type="single" value={p.adjustment.keep_original ? "original" : "adjusted"} onValueChange={v => { if (v) void keep(v === "original"); }} aria-label={t.autoAdjust} className={SEG_CLASS}>
        <ToggleGroupItem value="adjusted" className={SEG_ITEM}>{t.adjustedView}</ToggleGroupItem>
        <ToggleGroupItem value="original" className={SEG_ITEM}>{t.originalView}</ToggleGroupItem>
      </ToggleGroup>
      {adjustError && <p className="err" role="alert">{adjustError}</p>}</div></section>}
    {!p.available && <p className="note">{t.offlinePhoto}</p>}
    {p.description && <><Separator className="my-3" /><section className="say"><h3>{t.scene}</h3><p>{p.description.text}</p>{p.description.inferred && <p className="soft small">{t.modelSaid}</p>}</section></>}
  </>;
}

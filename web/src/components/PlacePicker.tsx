import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "../api";
import { t } from "../i18n";
import type { PlaceCandidate, PlaceInput } from "../types";

export interface PlacePickerHandle {
  /** 解析当前输入对应的地点；若候选尚未返回，先等请求完成再决定选候选还是按自定义城市保存。 */
  resolve(): Promise<{ place: PlaceInput; label: string } | null>;
}

interface Props {
  value?: string;
  onValueChange?(v: string): void;
  /** 为 false 时隐藏候选列表（例如对话框里已经点选好某一项）。默认 true。 */
  showList?: boolean;
  ariaLabel?: string;
  disabled?: boolean;
  autoFocus?: boolean;
  optionTabIndex?: number;
  scrollOnFocus?: boolean;
  onPick(place: PlaceInput, label: string): void;
  /** 传入后在输入框按 Esc 会阻止冒泡并调用，用于看大图内嵌编辑。 */
  onEscape?(): void;
  /** 传入后在输入框按回车由外部决定提交时机，不直接调用 onPick。 */
  onEnter?(): void;
  onError?(msg: string): void;
}

export const PlacePicker = forwardRef<PlacePickerHandle, Props>(function PlacePicker(
  {
    value,
    onValueChange,
    showList = true,
    ariaLabel = t.fixPlace,
    disabled = false,
    autoFocus = true,
    optionTabIndex,
    scrollOnFocus = false,
    onPick,
    onEscape,
    onEnter,
    onError,
  },
  ref,
) {
  const [inner, setInner] = useState("");
  const q = value !== undefined ? value : inner;
  const setQ = (next: string) => {
    if (value === undefined) setInner(next);
    onValueChange?.(next);
  };
  const composing = useRef(false);
  const timer = useRef<number | null>(null), gen = useRef(0);
  const inflight = useRef<{ q: string; promise: Promise<PlaceCandidate[]>; stop: AbortController } | null>(null);
  const [result, setResult] = useState<{ q: string; items: PlaceCandidate[] } | null>(null);
  const [active, setActive] = useState(0);
  const [resolving, setResolving] = useState(false);

  const typed = q.trim(), fresh = result?.q === typed, items = fresh ? result.items : [];
  const busy = disabled || resolving;

  const cancelPending = () => {
    if (timer.current !== null) { clearTimeout(timer.current); timer.current = null; }
    inflight.current?.stop.abort();
    inflight.current = null;
  };

  useEffect(() => {
    if (!showList) { cancelPending(); return; }
    cancelPending();
    const run = () => {
      timer.current = null;
      const stop = new AbortController();
      const promise = api.places(typed, stop.signal);
      inflight.current = { q: typed, promise, stop };
      void promise.then(list => {
        if (inflight.current?.promise === promise) inflight.current = null;
        setResult({ q: typed, items: list });
        setActive(0);
      }, () => {
        if (inflight.current?.promise === promise) inflight.current = null;
      });
    };
    if (typed) timer.current = window.setTimeout(run, 120);
    else run();
    return cancelPending;
  }, [typed, showList]);

  useEffect(() => () => { gen.current++; cancelPending(); }, []);

  const options: ({ kind: "pick"; item: PlaceCandidate } | { kind: "typed"; text: string })[] = [
    ...items.map(item => ({ kind: "pick" as const, item })),
    ...(typed ? [{ kind: "typed" as const, text: typed }] : []),
  ];

  const toPicked = (opt: (typeof options)[number]): { place: PlaceInput; label: string } => (
    opt.kind === "pick"
      ? { place: { country: opt.item.country, province: opt.item.province, city: opt.item.city }, label: opt.item.name }
      : { place: { city: opt.text }, label: opt.text }
  );

  const resolve = async (): Promise<{ place: PlaceInput; label: string } | null> => {
    if (fresh) {
      const pick = options[active] ?? options[0];
      return pick ? toPicked(pick) : null;
    }
    const id = gen.current;
    setResolving(true);
    try {
      let list: PlaceCandidate[];
      if (inflight.current?.q === typed) {
        list = await inflight.current.promise;
      } else {
        cancelPending();
        const stop = new AbortController();
        const promise = api.places(typed, stop.signal);
        inflight.current = { q: typed, promise, stop };
        list = await promise;
        if (inflight.current?.promise === promise) inflight.current = null;
      }
      if (gen.current !== id) return null;
      setResult({ q: typed, items: list });
      setActive(0);
      if (list[0]) return { place: { country: list[0].country, province: list[0].province, city: list[0].city }, label: list[0].name };
      if (typed) return { place: { city: typed }, label: typed };
      return null;
    } catch (e) {
      if (gen.current === id) onError?.((e as Error).message);
      return null;
    } finally {
      if (gen.current === id) setResolving(false);
    }
  };

  useImperativeHandle(ref, () => ({ resolve }));

  const enter = async () => {
    if (busy) return;
    if (onEnter) { onEnter(); return; }
    const picked = await resolve();
    if (picked) onPick(picked.place, picked.label);
  };

  return <>
    <Input
      autoFocus={autoFocus}
      aria-label={ariaLabel}
      placeholder={t.placeHint}
      value={q}
      disabled={busy}
      onFocus={scrollOnFocus ? e => e.currentTarget.scrollIntoView({ block: "center" }) : undefined}
      onCompositionStart={() => { composing.current = true; }}
      onCompositionEnd={() => { composing.current = false; }}
      onChange={e => setQ(e.target.value)}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing || composing.current) return;
        if (e.key === "Escape" && onEscape) { e.preventDefault(); e.stopPropagation(); onEscape(); }
        else if (e.key === "Enter") { e.preventDefault(); void enter(); }
        else if (e.key === "ArrowDown" && showList && options.length) { e.preventDefault(); setActive(i => (i + 1) % options.length); }
        else if (e.key === "ArrowUp" && showList && options.length) { e.preventDefault(); setActive(i => (i - 1 + options.length) % options.length); }
      }}
    />
    {showList && options.length > 0 && <div role="listbox" aria-label={t.placeHint} className="mt-1.5 grid max-h-56 gap-0.5 overflow-y-auto rounded-lg border border-border bg-popover p-1">
      {options.map((opt, i) => <Button
        key={opt.kind === "pick" ? `${opt.item.country ?? ""}|${opt.item.province ?? ""}|${opt.item.city ?? ""}|${i}` : `typed:${opt.text}`}
        type="button"
        variant="ghost"
        role="option"
        tabIndex={optionTabIndex}
        aria-selected={i === active}
        disabled={busy}
        className={i === active ? "h-auto min-h-9 w-full justify-start whitespace-normal px-2.5 py-1.5 text-left text-sm font-normal bg-accent text-accent-foreground" : "h-auto min-h-9 w-full justify-start whitespace-normal px-2.5 py-1.5 text-left text-sm font-normal"}
        onMouseEnter={() => setActive(i)}
        onClick={() => { const p = toPicked(opt); onPick(p.place, p.label); }}
      >
        {opt.kind === "pick" ? opt.item.name : t.useTypedPlace(opt.text)}
      </Button>)}
    </div>}
  </>;
});

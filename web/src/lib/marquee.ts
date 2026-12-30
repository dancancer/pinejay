import { useEffect, useRef, type RefObject } from "react";

/** 框的四条边，按照片墙自己的坐标算，滚动后不变。 */
export interface Area { left: number; top: number; right: number; bottom: number }

const START = 6; // 拖过这么多像素才算框选，手抖的点击照常打开照片
const EDGE = 48; // 离上下边这么近时自动滚动

/** 每帧滚多少：离边越近越快，拖到外面最快。 */
export function edgeSpeed(y: number, top: number, bottom: number): number {
  const over = y < top + EDGE ? y - top - EDGE : y > bottom - EDGE ? y - bottom + EDGE : 0;
  return Math.round(Math.max(-1, Math.min(1, over / (EDGE * 2))) * 26);
}

/**
 * 鼠标在照片墙上拖出一个框，框到的照片都选上，原来选好的保留；Esc 放弃这一次。
 * 手机上拖动是滚动，不做框选。框直接改样式，不为每次移动重画整面墙。
 */
export function useMarquee({ box, frame, on, hit, picked, onPick }: {
  box: RefObject<HTMLElement | null>; frame: RefObject<HTMLElement | null>; on: boolean;
  hit(area: Area): number[]; picked: Set<number>; onPick(next: Set<number>): void;
}) {
  const now = useRef({ hit, picked, onPick });
  now.current = { hit, picked, onPick };
  useEffect(() => {
    const el = box.current, sc = el?.closest<HTMLElement>("[data-scroll]");
    if (!on || !el || !sc) return;
    let stop: ((undo?: boolean) => void) | null = null;
    const down = (e: PointerEvent) => {
      if (e.pointerType !== "mouse" || e.button !== 0 || stop) return;
      const target = e.target as HTMLElement, control = target.closest("a, button, input, select, textarea, [role='button'], [role='menu'], [role='dialog']");
      if (control && !control.closest(".tile") || !(el.contains(target) || target.contains(el))) return;
      const edge = sc.getBoundingClientRect();
      if (e.clientX >= edge.left + sc.clientWidth) return; // 在拖滚动条
      const at = (x: number, y: number) => { const r = el.getBoundingClientRect(); return { x: x - r.left, y: y - r.top }; };
      const from = at(e.clientX, e.clientY), base = new Set(now.current.picked);
      let x = e.clientX, y = e.clientY, raf = 0, last = "";
      const draw = () => {
        const v = sc.getBoundingClientRect(), speed = edgeSpeed(y, v.top, v.top + sc.clientHeight);
        if (speed) sc.scrollTop += speed;
        const to = at(x, y), a = { left: Math.min(from.x, to.x), right: Math.max(from.x, to.x), top: Math.min(from.y, to.y), bottom: Math.max(from.y, to.y) };
        const f = frame.current;
        if (f) f.style.cssText = `display:block;left:${a.left}px;top:${a.top}px;width:${a.right - a.left}px;height:${a.bottom - a.top}px`;
        const ids = now.current.hit(a), key = ids.join();
        if (key !== last) { last = key; now.current.onPick(new Set([...base, ...ids])); }
        raf = requestAnimationFrame(draw);
      };
      const move = (m: PointerEvent) => {
        x = m.clientX; y = m.clientY;
        if (!raf && Math.hypot(x - e.clientX, y - e.clientY) >= START) { document.body.classList.add("framing"); getSelection()?.removeAllRanges(); draw(); }
      };
      const up = () => stop?.();
      const key = (k: KeyboardEvent) => { if (k.key === "Escape" && raf) { k.preventDefault(); k.stopPropagation(); stop?.(true); } };
      const blur = () => stop?.();
      stop = undo => {
        stop = null;
        removeEventListener("pointermove", move); removeEventListener("pointerup", up); removeEventListener("pointercancel", up); removeEventListener("blur", blur);
        removeEventListener("keydown", key, true);
        document.body.classList.remove("framing");
        if (frame.current) frame.current.style.cssText = "";
        if (!raf) return;
        cancelAnimationFrame(raf);
        if (undo) now.current.onPick(base);
        // 松手时浏览器还会补一次点击，别让它把照片打开；放弃时鼠标还按着，等真正松手后再放行
        const swallow = (c: MouseEvent) => { c.preventDefault(); c.stopPropagation(); };
        addEventListener("click", swallow, true);
        const free = () => setTimeout(() => removeEventListener("click", swallow, true));
        if (undo) addEventListener("pointerup", free, { once: true }); else free();
      };
      addEventListener("pointermove", move); addEventListener("pointerup", up); addEventListener("pointercancel", up); addEventListener("blur", blur);
      addEventListener("keydown", key, true);
    };
    // 图片默认会被浏览器当成文件拖走，框就断了
    const drag = (e: DragEvent) => { if (el.contains(e.target as Node)) e.preventDefault(); };
    sc.addEventListener("pointerdown", down); sc.addEventListener("dragstart", drag);
    return () => { stop?.(); sc.removeEventListener("pointerdown", down); sc.removeEventListener("dragstart", drag); };
  }, [on, box, frame]);
}

import { useEffect, useRef, useState, type RefObject } from "react";
import { enterFullscreen, exitFullscreen, isFullscreen } from "./slideshow";
import { readStorage, writeStorage } from "./theme";

/** 看大图时自动播放每张停几秒。和电视上的全屏轮播分开记，那边一般要慢得多。 */
export const AUTOPLAY_SECONDS = [3, 5, 10, 30] as const;
export const readAutoplaySeconds = (): number => {
  const n = Number(readStorage("viewer.seconds"));
  return (AUTOPLAY_SECONDS as readonly number[]).includes(n) ? n : 5;
};

/** 记在这台设备上的界面选择。 */
export function useStored<T extends string>(key: string, first: () => T): [T, (v: T) => void] {
  const [value, set] = useState<T>(first);
  return [value, v => { set(v); writeStorage(key, v); }];
}

/** 全屏状态。整页进入全屏，菜单和提示才显示得出来；离开大图时退出由这里打开的全屏。 */
export function useFullscreen(): [boolean, () => void] {
  const [full, setFull] = useState(isFullscreen), mine = useRef(false);
  useEffect(() => {
    const change = () => setFull(isFullscreen());
    const events = ["fullscreenchange", "webkitfullscreenchange"];
    for (const e of events) document.addEventListener(e, change);
    return () => {
      for (const e of events) document.removeEventListener(e, change);
      if (mine.current) exitFullscreen();
    };
  }, []);
  return [full, () => { if (isFullscreen()) exitFullscreen(); else { mine.current = true; enterFullscreen(); } }];
}

const IDLE_MS = 3000;
/** 全屏时几秒不动就算闲着；动鼠标、点一下屏幕或按 Tab 就醒，手指滑动翻页不算。鼠标停在工具条、列表上或菜单开着时不算。 */
export function useIdle(on: boolean, box: RefObject<HTMLElement | null>): boolean {
  const [idle, setIdle] = useState(false);
  useEffect(() => {
    setIdle(false);
    if (!on) return;
    let timer = 0, mouse = false, x = -1, y = -1;
    const wake = () => { clearTimeout(timer); setIdle(false); timer = window.setTimeout(rest, IDLE_MS); };
    const rest = () => {
      if (document.querySelector('[role="menu"]') || (mouse && box.current?.querySelector(".vbar:hover, .film:hover, .strip:hover"))) { wake(); return; }
      if (document.activeElement?.closest(".vbar, .film, .strip, .turn, .vshow")) box.current?.focus({ preventScroll: true });
      setIdle(true);
    };
    const move = (e: PointerEvent) => {
      mouse = e.pointerType === "mouse";
      if (!mouse || Math.hypot(e.clientX - x, e.clientY - y) < 3) return; // 画面在光标下变化时，有的浏览器也会发一次移动
      x = e.clientX; y = e.clientY;
      wake();
    };
    const key = (e: KeyboardEvent) => { if (e.key === "Tab") wake(); };
    addEventListener("pointermove", move); addEventListener("click", wake, true); addEventListener("keydown", key);
    wake();
    return () => { clearTimeout(timer); removeEventListener("pointermove", move); removeEventListener("click", wake, true); removeEventListener("keydown", key); };
  }, [on, box]);
  return idle;
}

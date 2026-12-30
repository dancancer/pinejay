import { useEffect, useState, type RefObject } from "react";

/** 手机上右侧的年份平时不出现，免得挡住最右一列照片；滚动时为真，停下 1.4 秒后变回假。 */
export function useAwake(nav: RefObject<HTMLElement | null>, count: number): boolean {
  const [awake, setAwake] = useState(false);
  useEffect(() => {
    const sc = nav.current?.closest("[data-scroll]");
    if (!sc) return;
    let timer = 0;
    const on = () => {
      if (!matchMedia("(max-width: 760px)").matches) return;
      setAwake(true); clearTimeout(timer); timer = window.setTimeout(() => setAwake(false), 1400);
    };
    sc.addEventListener("scroll", on, { passive: true });
    return () => { clearTimeout(timer); sc.removeEventListener("scroll", on); };
  }, [nav, count]);
  return awake;
}

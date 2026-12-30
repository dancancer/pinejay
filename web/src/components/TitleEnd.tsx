import { createContext, useContext, type ReactNode } from "react";
import { createPortal } from "react-dom";

/** 顶栏右端的位置；宽屏的默认主题把标题行右边的按钮放到那里，其他情况为空，按钮留在标题行。 */
export const TopEnd = createContext<HTMLElement | null>(null);

export function TitleEnd({ children, stay }: { children: ReactNode; stay?: boolean }) {
  const slot = useContext(TopEnd), end = <span className="title-end">{children}</span>;
  return slot && !stay ? createPortal(end, slot) : end;
}

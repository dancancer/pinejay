import { Check } from "lucide-react";
import { t } from "../i18n";
import type { DayHeaderProps } from "../looks";

/** 日期旁的方框：点一下选中这一整天。鼠标移到日期上才出现，正在选照片时一直在。 */
export function DayPick({ pick, date }: { pick: DayHeaderProps["pick"]; date: Date }) {
  if (!pick) return null;
  const name = pick.all ? t.unpickDay : t.pickDay;
  return <button type="button" className="day-pick" aria-pressed={pick.all} aria-label={`${name} ${t.monthDay(date)}`} title={name} onClick={pick.toggle}><Check size={14} strokeWidth={3} /></button>;
}

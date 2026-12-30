import { t } from "../i18n";
import { pickDayPlace } from "../looks";
import type { Photo } from "../types";

/** 日期标题里的地名。“推测”两个字放在地名前面：地名太长被截断时也看得到，手机上不用悬停。 */
export function DayPlace({ photos }: { photos: Photo[] }) {
  const info = pickDayPlace(photos);
  if (!info) return null;
  if (info.sure) return <span className="pl">{info.text}</span>;
  return <span className="pl guess">
    <span className="guess-tag" aria-hidden="true">{t.guessedShort}</span>
    <span className="sr">{t.guessedPlace}</span>
    <span className="guess-text">{info.text}</span>
  </span>;
}

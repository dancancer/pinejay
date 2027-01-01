import { MapPin } from "lucide-react";
import { Fragment } from "react";
import { t } from "../i18n";
import { pickDayPlace } from "../looks";
import type { Photo } from "../types";

/** 日期标题里的地名。多数日子的地点是推测的，逐个写“推测”太吵：推测的只画虚线，确定的才加定位图标。 */
export function DayPlace({ photos }: { photos: Photo[] }) {
  const places = pickDayPlace(photos);
  if (!places.length) return null;
  return <span className="pl">{places.map((x, i) => <Fragment key={x.name}>
    {i > 0 && " · "}
    {x.sure
      ? <><MapPin className="place-pin" aria-hidden="true" />{x.name}</>
      : <><span className="sr">{t.guessedPlace} </span><span className="guess-text" title={t.guessedPlace}>{x.name}</span></>}
  </Fragment>)}</span>;
}

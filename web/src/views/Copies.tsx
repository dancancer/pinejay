import { useEffect, useState } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api } from "../api";
import { t } from "../i18n";
import { go } from "../lib/hooks";
import { size } from "../lib/size";
import type { CopyGroups } from "../types";

export function Copies() {
  const [found, set] = useState<CopyGroups>(), [error, fail] = useState("");
  const more = (offset: number) => void api.copies(offset).then(next => set(now => offset && now ? { ...next, groups: [...now.groups, ...next.groups] } : next), (e: Error) => fail(e.message));
  useEffect(() => more(0), []);
  return <div className="page narrow"><header className="title"><h1>{t.copies}</h1><Button variant="secondary" className="ml-auto" onClick={() => go("/settings")}>{t.back}</Button></header>
    <ErrorMsg>{error}</ErrorMsg>
    {found && (found.total ? <p className="soft">{t.copiesHint(found.photos, size(found.bytes))}</p> : <div className="empty"><h2>{t.copiesNone}</h2></div>)}
    <ul className="copies">{found?.groups.map(g => <li key={g.photo.id}>{(g.photo.small_url ?? g.photo.thumb_url) ? <img src={(g.photo.small_url ?? g.photo.thumb_url)!} alt={g.photo.description ?? ""} loading="lazy" /> : <span />}
      <div><p className="path flex flex-wrap items-center gap-x-2 gap-y-1"><span>{g.kept.path}/{g.kept.name}</span><Badge variant="secondary" className="bg-accent text-accent-foreground font-normal">{t.copiesKept}</Badge></p>{g.copies.map(c => <p key={c.photo_id} className="soft path">{c.path}/{c.name}</p>)}</div></li>)}</ul>
    {found && found.groups.length < found.total && <div className="acts"><Button variant="secondary" onClick={() => more(found.groups.length)}>{t.copiesMore}</Button></div>}
  </div>;
}

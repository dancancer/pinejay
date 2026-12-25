import { EyeOff, GitMerge, Pencil, UserRound } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { api, ApiError } from "../api";
import { Ask, Dialog, NameAlbum } from "../Dialog";
import { t } from "../i18n";
import { go, useAsync } from "../lib/hooks";
import type { Library, Person, Scan } from "../types";

const Face = ({ p }: { p: Person }) => <span className="face">{p.face_url ? <img src={p.face_url} alt="" loading="lazy" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <UserRound size={34} strokeWidth={1.4} />}</span>;

export function People({ library, scan, changed }: { library: Library | undefined; scan: Scan | null; changed(): void }) {
  const state = library?.features.people, [hidden, showHidden] = useState(false), [error, fail] = useState("");
  const { data, reload } = useAsync(() => api.people(hidden), [hidden]);
  const progress = scan?.progress.people, busy = scan?.insight.stage === "people", step = Math.floor((progress?.done ?? 0) / 200);
  useEffect(reload, [step, busy, reload]);
  if (!state) return null;
  const enable = () => api.saveSettings({ people_enabled: true }).then(changed, (e: Error) => fail(e.message));
  if (state !== "ready") return <div className="page"><header className="title"><h1>{t.people}</h1></header><div className="empty"><h2>{t.peopleIntro}</h2><p>{state === "off" ? t.peopleIntroHint : t.semanticMissing}</p>
    {state === "off" && <Button className="mt-2" onClick={() => void enable()}>{t.peopleOn}</Button>}{error && <p className="err" role="alert">{error}</p>}</div></div>;
  const problem = scan?.insight.people_problem, finished = !busy && (progress?.done ?? 0) >= (progress?.total ?? 1);
  return <div className="page"><header className="title"><h1>{hidden ? t.peopleHidden : t.people}</h1><Button variant="secondary" className="ml-auto" onClick={() => showHidden(v => !v)}>{hidden ? t.back : t.peopleHidden}</Button></header>
    {problem && <p className="note">{problem}</p>}
    {data && !data.length && <div className="empty"><h2>{hidden ? t.peopleNoHidden : finished ? t.peopleNone : t.peopleLooking}</h2>{!hidden && <p>{finished ? t.peopleNoneHint : t.usable}</p>}</div>}
    <ul className="people">{data?.map(p => <li key={p.id}><button onClick={() => go(`/people/${p.id}`)}><Face p={p} /><b className={p.name ? "" : "soft"}>{p.name ?? t.whoIsThis}</b><span className="soft">{t.count(p.photos)}</span></button></li>)}</ul></div>;
}

export function PersonTitle({ id, onMerged }: { id: number; onMerged(): void }) {
  const { data: p, reload } = useAsync(() => api.person(id), [id]);
  const [doing, act] = useState<"name" | "merge" | "hide" | null>(null), [error, fail] = useState(""), [same, setSame] = useState<{ id: number; text: string } | null>(null);
  const run = useCallback((work: Promise<unknown>, then: () => void = reload) => { act(null); fail(""); return work.then(then, (e: Error) => fail(e.message)); }, [reload]);
  if (!p) return null;
  const merge = (keep: number, other: number) => { setSame(null); void run(api.mergePeople(keep, [other]), () => keep === id ? onMerged() : go(`/people/${keep}`, true)); };
  const name = (value: string) => { act(null); fail(""); api.editPerson(id, { name: value }).then(reload, (e: ApiError) => e.code === "name_taken" ? setSame({ id: e.details.person_id as number, text: value }) : fail(e.message)); };
  return <><Face p={p} />{p.name ? <h1>{p.name}</h1> : <Button onClick={() => act("name")}>{t.nameThis}</Button>}
    <span className="tools">
      {p.name && <Tooltip><TooltipTrigger asChild><Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.rename} onClick={() => act("name")}><Pencil className="size-[18px]" /></Button></TooltipTrigger><TooltipContent>{t.rename}</TooltipContent></Tooltip>}
      <Tooltip><TooltipTrigger asChild><Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.mergePerson} onClick={() => act("merge")}><GitMerge className="size-[18px]" /></Button></TooltipTrigger><TooltipContent>{t.mergePerson}</TooltipContent></Tooltip>
      {p.hidden ? <Button variant="secondary" onClick={() => void run(api.editPerson(id, { hidden: false }))}>{t.unhide}</Button>
        : <Tooltip><TooltipTrigger asChild><Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.hidePerson} onClick={() => act("hide")}><EyeOff className="size-[18px]" /></Button></TooltipTrigger><TooltipContent>{t.hidePerson}</TooltipContent></Tooltip>}
    </span>
    {error && <p className="err" role="alert">{error}</p>}
    {doing === "name" && <NameAlbum title={p.name ? t.rename : t.whoIsThis} label={t.personName} value={p.name ?? ""} yes={t.save} onNo={() => act(null)} onYes={name} />}
    {doing === "hide" && <Ask title={t.hidePerson} text={t.hidePersonAsk} yes={t.hidePerson} onNo={() => act(null)} onYes={() => void run(api.editPerson(id, { hidden: true }), () => go("/people", true))} />}
    {doing === "merge" && <Choose except={id} onNo={() => act(null)} onChoose={other => p.name || !other.name ? merge(id, other.id) : merge(other.id, id)} />}
    {same && <Ask title={t.mergePerson} text={t.samePersonAsk(same.text)} yes={t.mergeYes} onNo={() => setSame(null)} onYes={() => merge(same.id, id)} />}</>;
}

function Choose({ except, onChoose, onNo }: { except: number; onChoose(p: Person): void; onNo(): void }) {
  const { data } = useAsync(() => api.people(false), []);
  return <Dialog title={t.mergeWith} onClose={onNo}>
    <ul className="browse faces">
      {data?.filter(p => p.id !== except).map(p => (
        <li key={p.id}>
          <Button variant="ghost" className="w-full justify-start min-h-[48px] px-3 gap-3 font-normal" onClick={() => onChoose(p)}>
            <Face p={p} />
            <span>{p.name ?? t.whoIsThis}</span>
            <span className="ml-auto text-sm text-muted-foreground">{t.count(p.photos)}</span>
          </Button>
        </li>
      ))}
    </ul>
  </Dialog>;
}

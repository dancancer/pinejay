import { useCan } from "../lib/permissions";
import { EyeOff, GitMerge, Pencil, UserRound, X } from "lucide-react";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Button } from "@/components/ui/button";
import { api, ApiError } from "../api";
import { Ask, Dialog, NameAlbum } from "../Dialog";
import { lang, t } from "../i18n";
import { go, useAsync } from "../lib/hooks";
import type { Library, Person, Scan, TogetherPerson } from "../types";

const Face = ({ p }: { p: { face_url: string | null } }) => <span className="face">{p.face_url ? <img src={p.face_url} alt="" loading="lazy" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <UserRound size={34} strokeWidth={1.4} />}</span>;

export function People({ library, scan, readonly, changed }: { library: Library | undefined; scan: Scan | null; readonly?: boolean; changed(): void }) {
  const state = library?.features.people, [hidden, showHidden] = useState(false), [error, fail] = useState("");
  const { data, reload } = useAsync(() => api.people(hidden), [hidden]);
  const progress = scan?.progress.people, busy = scan?.insight.stage === "people", step = Math.floor((progress?.done ?? 0) / 200);
  useEffect(reload, [step, busy, reload]);
  if (!state) return null;
  const enable = () => api.saveSettings({ people_enabled: true }).then(changed, (e: Error) => fail(e.message));
  if (state !== "ready") return <div className="page"><header className="title"><h1>{t.people}</h1></header><div className="empty"><h2>{t.peopleIntro}</h2><p>{state === "off" ? t.peopleIntroHint : t.semanticMissing}</p>
    {!readonly && state === "off" && <Button className="mt-2" onClick={() => void enable()}>{t.peopleOn}</Button>}<ErrorMsg>{error}</ErrorMsg></div></div>;
  const problem = scan?.insight.people_problem, finished = !busy && (progress?.done ?? 0) >= (progress?.total ?? 1);
  return <div className="page"><header className="title"><h1>{hidden ? t.peopleHidden : t.people}</h1>{!readonly && <Button variant="secondary" className="ml-auto" onClick={() => showHidden(v => !v)}>{hidden ? t.back : t.peopleHidden}</Button>}</header>
    {problem && <p className="note">{problem}</p>}
    {data && !data.length && <div className="empty"><h2>{hidden ? t.peopleNoHidden : finished ? t.peopleNone : t.peopleLooking}</h2>{!hidden && <p>{finished ? t.peopleNoneHint : t.usable}</p>}</div>}
    <ul className="people">{data?.map(p => <li key={p.id}><button onClick={() => go(`/people/${p.id}`)}><Face p={p} /><b className={p.name ? "" : "soft"}>{p.name ?? t.whoIsThis}</b><span className="soft num">{t.count(p.photos)}</span></button></li>)}</ul></div>;
}

export function PersonTitle({ id, readonly, onMerged }: { id: number; readonly?: boolean; onMerged(): void }) {
  const can = useCan();
  const { data: p, reload } = useAsync(() => api.person(id), [id]);
  const [doing, act] = useState<"name" | "merge" | "hide" | null>(null), [error, fail] = useState(""), [same, setSame] = useState<{ id: number; text: string } | null>(null);
  const run = useCallback((work: Promise<unknown>, then: () => void = reload) => { act(null); fail(""); return work.then(then, (e: Error) => fail(e.message)); }, [reload]);
  if (!p) return null;
  const merge = (keep: number, other: number) => { setSame(null); void run(api.mergePeople(keep, [other]), () => keep === id ? onMerged() : go(`/people/${keep}`, true)); };
  const name = (value: string) => { act(null); fail(""); api.editPerson(id, { name: value }).then(reload, (e: ApiError) => !readonly && e.code === "name_taken" ? setSame({ id: e.details.person_id as number, text: value }) : fail(e.message)); };
  return <><Face p={p} />{p.name ? <h1>{p.name}</h1> : !can("info") ? <h1>{t.whoIsThis}</h1> : <Button onClick={() => act("name")}>{t.nameThis}</Button>}
    {can("info") && <span className="tools">
      {p.name && <Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.rename} title={t.rename} onClick={() => act("name")}><Pencil className="size-[18px]" /></Button>}
      {!readonly && <><Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.mergePerson} title={t.mergePerson} onClick={() => act("merge")}><GitMerge className="size-[18px]" /></Button>
      {p.hidden ? <Button variant="secondary" onClick={() => void run(api.editPerson(id, { hidden: false }))}>{t.unhide}</Button>
        : <Button variant="ghost" size="icon" className="size-10 rounded-full" aria-label={t.hidePerson} title={t.hidePerson} onClick={() => act("hide")}><EyeOff className="size-[18px]" /></Button>}</>}
    </span>}
    <ErrorMsg>{error}</ErrorMsg>
    {doing === "name" && <NameAlbum title={p.name ? t.rename : t.whoIsThis} label={t.personName} value={p.name ?? ""} yes={t.save} onNo={() => act(null)} onYes={name} />}
    {doing === "hide" && <Ask title={t.hidePerson} text={t.hidePersonAsk} yes={t.hidePerson} onNo={() => act(null)} onYes={() => void run(api.editPerson(id, { hidden: true }), () => { go("/people", true); document.querySelector<HTMLElement>("main")?.focus({ preventScroll: true }); })} />}
    {doing === "merge" && <Choose except={id} onNo={() => act(null)} onChoose={other => p.name || !other.name ? merge(id, other.id) : merge(other.id, id)} />}
    {same && <Ask title={t.mergePerson} text={t.samePersonAsk(same.text)} yes={t.mergeYes} onNo={() => setSame(null)} onYes={() => merge(same.id, id)} />}</>;
}

function Choose({ except, onChoose, onNo }: { except: number; onChoose(p: Person): void; onNo(): void }) {
  const { data } = useAsync(() => api.people(false), []);
  return <Dialog title={t.mergeWith} onClose={onNo}>
    <ul className="browse faces">
      {data?.filter(p => p.id !== except).map(p => (
        <li key={p.id}>
          <Button variant="ghost" className="w-full min-w-0 justify-start min-h-[48px] px-3 gap-3 font-normal" title={p.name ?? t.whoIsThis} onClick={() => onChoose(p)}>
            <Face p={p} />
            <span className="min-w-0 flex-1 truncate text-left">{p.name ?? t.whoIsThis}</span>
            <span className="shrink-0 text-sm text-muted-foreground">{t.count(p.photos)}</span>
          </Button>
        </li>
      ))}
    </ul>
  </Dialog>;
}

/** 人物页里的同框区：展示已叠加的人（可移出或存成自动相册），以及最常一起出现的最多 6 位已命名人物。 */
export function TogetherBar({
  personId,
  withIds,
  refreshKey,
  onAdd,
  onRemove,
  keep,
}: {
  personId: number;
  withIds: number[];
  refreshKey: number;
  onAdd(id: number): void;
  onRemove(id: number): void;
  keep?(defaultTitle: string): ReactNode;
}) {
  const withKey = withIds.join(",");
  const [others, setOthers] = useState<TogetherPerson[]>([]);
  const [selected, setSelected] = useState<Person[]>([]);
  const [main, setMain] = useState<Person | null>(null);

  useEffect(() => {
    let live = true;
    void api.person(personId).then(p => { if (live) setMain(p); }, () => { if (live) setMain(null); });
    return () => { live = false; };
  }, [personId, refreshKey]);

  useEffect(() => {
    const stop = new AbortController();
    api.personTogether(personId, withIds, stop.signal).then(
      list => { if (!stop.signal.aborted) setOthers(list); },
      () => { if (!stop.signal.aborted) setOthers([]); },
    );
    return () => stop.abort();
  }, [personId, withKey, refreshKey]);

  useEffect(() => {
    if (!withIds.length) { setSelected([]); return; }
    let live = true;
    void Promise.all(withIds.map(id => api.person(id).catch(() => null))).then(res => {
      if (live) setSelected(res.filter((x): x is Person => x !== null));
    });
    return () => { live = false; };
  }, [withKey, refreshKey]);

  if (!withIds.length && !others.length) return null;

  const allNames = [main?.name, ...selected.map(p => p.name)].filter((n): n is string => Boolean(n));
  const defaultTitle = lang === "en"
    ? (allNames.length === 2 ? `${allNames[0]} & ${allNames[1]}` : allNames.join(", "))
    : allNames.join("、");

  return (
    <section className="together" aria-label={withIds.length ? t.togetherMore : t.togetherWith}>
      {withIds.length > 0 && (
        <div className="together-selected">
          {selected.map(p => {
            const label = p.name ?? t.whoIsThis;
            return (
              <span key={p.id} className="together-chip">
                <Face p={p} />
                <span>{label}</span>
                <button type="button" aria-label={t.removePerson(label)} title={t.removePerson(label)} onClick={() => onRemove(p.id)}>
                  <X size={14} aria-hidden="true" />
                </button>
              </span>
            );
          })}
          {keep?.(defaultTitle)}
        </div>
      )}
      {others.length > 0 && (
        <div className="together-group">
          <span className="together-label">{withIds.length ? t.togetherMore : t.togetherWith}</span>
          <div className="together-row" role="list">
            {others.map(p => (
              <button key={p.id} type="button" role="listitem" className="together-card" onClick={() => onAdd(p.id)}>
                <Face p={p} />
                <span className="together-info">
                  <b title={p.name}>{p.name}</b>
                  <span className="soft num">{t.togetherCount(p.photos)}</span>
                </span>
              </button>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}

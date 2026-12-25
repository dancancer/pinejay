import { Images, Plus } from "lucide-react";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api } from "../api";
import { t } from "../i18n";
import { go, useAsync } from "../lib/hooks";
import type { Album, Trip } from "../types";

const FIRST = 6;
const Cover = ({ id }: { id: number | null }) => <span className="cover">{id ? <img src={`/api/v1/photos/${id}/thumb`} alt="" loading="lazy" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <Images size={30} strokeWidth={1.4} />}</span>;
const day = (text: string) => new Date(`${text}T00:00:00`);
export const span = (trip: Pick<Trip, "from" | "to">) => t.span(day(trip.from), day(trip.to));

export function Albums({ albums, onOpen, onNew }: { albums: Album[] | undefined; onOpen(id: number): void; onNew(): void }) {
  const { data: trips } = useAsync(api.trips, []), [all, showAll] = useState(false);
  return <div className="page">
    {!!trips?.length && <><header className="title"><h1>{t.trips}</h1>{trips.length > FIRST && <Button variant="secondary" className="ml-auto" aria-expanded={all} onClick={() => showAll(v => !v)}>{all ? t.tripsLess : t.tripsAll(trips.length)}</Button>}</header>
      <ul className="albums trips">{trips.slice(0, all ? undefined : FIRST).map(x => <li key={x.from}><button onClick={() => go(`/trip?from=${x.from}&to=${x.to}`)}>
        <Cover id={x.cover_photo_id} /><b>{x.title}</b><span className="soft">{span(x)}</span><span className="soft">{t.count(x.photos)}</span></button></li>)}</ul></>}
    <header className="title"><h1>{t.albums}</h1><Button variant="secondary" className="ml-auto" onClick={onNew}><Plus className="size-4" />{t.newAlbum}</Button></header>
    {albums && !albums.length && <div className="empty"><h2>{t.emptyAlbums}</h2><p>{t.emptyAlbumsHint}</p></div>}
    <ul className="albums">{albums?.map(a => <li key={a.id}><button onClick={() => onOpen(a.id)}>
      <Cover id={a.cover_photo_id} /><b>{a.title}</b><span className="soft inline-flex items-center gap-2">{t.count(a.photos)}{a.filters && <Badge variant="secondary" className="bg-accent text-accent-foreground font-normal">{t.autoAlbum}</Badge>}</span></button></li>)}</ul>
  </div>;
}

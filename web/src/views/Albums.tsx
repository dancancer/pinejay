import { Plus } from "lucide-react";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api } from "../api";
import { t } from "../i18n";
import { useAsync } from "../lib/hooks";
import { useLookSpec } from "../looks";
import type { Album, Trip } from "../types";

const day = (text: string) => new Date(`${text}T00:00:00`);
export const span = (trip: Pick<Trip, "from" | "to">) => t.span(day(trip.from), day(trip.to));

export function Albums({ albums, onOpen, onNew }: { albums: Album[] | undefined; onOpen(id: number): void; onNew(): void }) {
  const spec = useLookSpec();
  const { data: trips } = useAsync(api.trips, []), [all, showAll] = useState(false);
  const TripsList = spec.TripsList;
  const AlbumCover = spec.AlbumCover;
  return <div className="page">
    {!!trips?.length && <TripsList trips={trips} all={all} onToggleAll={() => showAll(v => !v)} />}
    <header className={trips?.length ? "title albums-section-title" : "title"}>
      <h1>{t.albums}</h1>
      <Button variant="secondary" className="ml-auto" onClick={onNew}><Plus className="size-4" />{t.newAlbum}</Button>
    </header>
    {albums && !albums.length && <div className="empty"><h2>{t.emptyAlbums}</h2><p>{t.emptyAlbumsHint}</p></div>}
    <ul className="albums">
      {albums?.map(a => (
        <li key={a.id}>
          <button onClick={() => onOpen(a.id)}>
            <AlbumCover id={a.cover_photo_id} url={a.cover_url} album={a} />
            <b>{a.title}</b>
            <span className="meta soft num inline-flex items-center gap-2">
              <span>{t.count(a.photos)}</span>
              {a.filters && <Badge variant="secondary" className="bg-accent text-accent-foreground font-normal">{t.autoAlbum}</Badge>}
            </span>
          </button>
        </li>
      ))}
    </ul>
  </div>;
}

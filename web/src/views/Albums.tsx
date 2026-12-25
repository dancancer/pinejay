import { ListTodo, Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api } from "../api";
import { t } from "../i18n";
import { useAsync } from "../lib/hooks";
import { useLookSpec } from "../looks";
import type { Album, Trip } from "../types";

const day = (text: string) => new Date(`${text}T00:00:00`);
export const span = (trip: Pick<Trip, "from" | "to">) => t.span(day(trip.from), day(trip.to));

export function Albums({ albums, todoAlbumId, readonly, onOpen, onNew }: { albums: Album[] | undefined; todoAlbumId?: number | null; readonly?: boolean; onOpen(id: number): void; onNew(): void }) {
  const spec = useLookSpec();
  const { data: trips } = useAsync(api.trips, []), [all, showAll] = useState(false);
  const ordered = useMemo(() => {
    if (!albums || !todoAlbumId) return albums;
    const todo = albums.find(a => a.id === todoAlbumId);
    return todo ? [todo, ...albums.filter(a => a.id !== todoAlbumId)] : albums;
  }, [albums, todoAlbumId]);
  const TripsList = spec.TripsList;
  const AlbumCover = spec.AlbumCover;
  return <div className="page">
    {!!trips?.length && <TripsList trips={trips} all={all} onToggleAll={() => showAll(v => !v)} />}
    <header className={trips?.length ? "title albums-section-title" : "title"}>
      <h1>{t.albums}</h1>
      {!readonly && <Button variant="secondary" className="ml-auto" onClick={onNew}><Plus className="size-4" />{t.newAlbum}</Button>}
    </header>
    {ordered && !ordered.length && <div className="empty"><h2>{t.emptyAlbums}</h2><p>{t.emptyAlbumsHint}</p></div>}
    <ul className="albums">
      {ordered?.map(a => {
        const isTodo = a.id === todoAlbumId;
        return (
          <li key={a.id} data-todo={isTodo ? "true" : undefined}>
            <button onClick={() => onOpen(a.id)}>
              <AlbumCover id={a.cover_photo_id} url={a.cover_url} album={a} />
              <span className="flex items-center gap-1.5 min-w-0">
                {isTodo && <ListTodo className="size-4 shrink-0 text-primary" aria-hidden="true" />}
                <b className="min-w-0">{a.title}</b>
                {isTodo && a.title !== t.todoAlbum && <span className="sr-only">（{t.todoAlbum}）</span>}
              </span>
              <span className="meta soft num inline-flex items-center gap-2">
                <span>{t.count(a.photos)}</span>
                {a.filters && <Badge variant="secondary" className="bg-accent text-accent-foreground font-normal">{t.autoAlbum}</Badge>}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  </div>;
}

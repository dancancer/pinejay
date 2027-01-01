import { Archive, ArrowLeft, ArrowLeftRight, ArrowRight, ListTodo, Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";
import { api } from "../api";
import { t } from "../i18n";
import { useAsync } from "../lib/hooks";
import { OrderSwitch } from "../components/OrderSwitch";
import { ALBUM_LIST_ORDERS, orderAlbums, parseOrder, TRIP_ORDERS, type AlbumListOrder, type TripOrder } from "../lib/source";
import { readStorage, writeStorage } from "../lib/theme";
import { useLookSpec } from "../looks";
import type { Album, Trip } from "../types";

const day = (text: string) => new Date(`${text}T00:00:00`);
export const span = (trip: Pick<Trip, "from" | "to">) => t.span(day(trip.from), day(trip.to));

export function Albums({ albums, archived = 0, todoAlbumId, readonly, onOpen, onArchive, onNew, reload }: { albums: Album[] | undefined; archived?: number; todoAlbumId?: number | null; readonly?: boolean; onOpen(id: number): void; onArchive(): void; onNew(): void; reload(): void }) {
  const spec = useLookSpec();
  const { data: trips } = useAsync(api.trips, []), [all, showAll] = useState(false);
  const [tripOrder, setTripOrder] = useState(() => parseOrder(readStorage("trip-order"), TRIP_ORDERS, "newest"));
  // 接口给的是最近的在前
  const sortedTrips = useMemo(() => trips && tripOrder === "oldest" ? [...trips].reverse() : trips, [trips, tripOrder]);
  const pickTripOrder = (v: TripOrder) => { setTripOrder(v); writeStorage("trip-order", v); };
  const [albumOrder, setAlbumOrder] = useState(() => parseOrder(readStorage("album-order"), ALBUM_LIST_ORDERS, "manual"));
  const pickAlbumOrder = (v: AlbumListOrder) => { setAlbumOrder(v); writeStorage("album-order", v); };
  const ordered = useMemo(() => {
    if (!albums) return albums;
    const todo = todoAlbumId ? albums.find(a => a.id === todoAlbumId) : undefined;
    return [...(todo ? [todo] : []), ...orderAlbums(albums.filter(a => a !== todo), albumOrder)];
  }, [albums, todoAlbumId, albumOrder]);
  const sortable = (ordered?.filter(a => a.id !== todoAlbumId).length ?? 0) > 1;
  const [arranging, arrange] = useState(false), canArrange = !readonly && sortable && albumOrder === "manual";
  const move = (id: number, delta: number) => {
    if (!ordered) return;
    const ids = ordered.map(a => a.id), from = ids.indexOf(id);
    ids.splice(from, 1);
    ids.splice(from + delta, 0, id);
    void api.orderAlbums(ids).then(reload, (e: Error) => toast.error(e.message));
  };
  const TripsList = spec.TripsList;
  const AlbumCover = spec.AlbumCover;
  return <div className="page">
    {!!sortedTrips?.length && <TripsList trips={sortedTrips} order={tripOrder} onOrder={pickTripOrder} all={all} onToggleAll={() => showAll(v => !v)} />}
    <header className={`title flex-wrap gap-y-2.5${trips?.length ? " albums-section-title" : ""}`}>
      <h1>{t.albums}</h1>
      {sortable && <div className="ml-auto max-sm:order-last max-sm:ml-0 max-sm:basis-full"><OrderSwitch value={albumOrder} options={ALBUM_LIST_ORDERS} onChange={pickAlbumOrder} label={t.albumListOrder} /></div>}
      {(archived > 0 || !readonly) && <div className={`flex flex-wrap justify-end gap-2 ${sortable ? "max-sm:ml-auto" : "ml-auto"}`}>
        {/* 归档里常有证件和病历，只放文字入口，不拿照片当封面 */}
        {archived > 0 && <Button variant="secondary" aria-label={`${t.archive} ${archived.toLocaleString()}`} onClick={onArchive}><Archive className="size-4" />{t.archive}<span className="soft num font-normal">{archived.toLocaleString()}</span></Button>}
        {canArrange && <Button variant={arranging ? "default" : "secondary"} aria-pressed={arranging} onClick={() => arrange(v => !v)}>{!arranging && <ArrowLeftRight className="size-4" />}{arranging ? t.done : t.albumArrange}</Button>}
        {!readonly && <Button variant="secondary" onClick={onNew}><Plus className="size-4" />{t.newAlbum}</Button>}
      </div>}
    </header>
    {ordered && !ordered.length && <div className="empty"><h2>{t.emptyAlbums}</h2><p>{t.emptyAlbumsHint}</p></div>}
    <ul className="albums">
      {ordered?.map((a, i) => {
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
            {arranging && canArrange && !isTodo && <div className="flex gap-1">
              <Button size="icon" variant="ghost" aria-label={t.albumEarlier} title={t.albumEarlier} disabled={!i || ordered[i - 1]?.id === todoAlbumId} onClick={() => move(a.id, -1)}><ArrowLeft /></Button>
              <Button size="icon" variant="ghost" aria-label={t.albumLater} title={t.albumLater} disabled={i === ordered.length - 1} onClick={() => move(a.id, 1)}><ArrowRight /></Button>
            </div>}
          </li>
        );
      })}
    </ul>
  </div>;
}

import { Images, Plus } from "lucide-react";
import { t } from "../i18n";
import type { Album } from "../types";

export function Albums({ albums, onOpen, onNew }: { albums: Album[] | undefined; onOpen(id: number): void; onNew(): void }) {
  return <div className="page">
    <header className="title"><h1>{t.albums}</h1><button className="btn" onClick={onNew}><Plus size={17} />{t.newAlbum}</button></header>
    {albums && !albums.length && <div className="empty"><h2>{t.emptyAlbums}</h2><p>{t.emptyAlbumsHint}</p></div>}
    <ul className="albums">{albums?.map(a => <li key={a.id}><button onClick={() => onOpen(a.id)}>
      <span className="cover">{a.cover_photo_id ? <img src={`/api/v1/photos/${a.cover_photo_id}/thumb`} alt="" loading="lazy" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <Images size={30} strokeWidth={1.4} />}</span>
      <b>{a.title}</b><span className="soft">{t.count(a.photos)}</span></button></li>)}</ul>
  </div>;
}

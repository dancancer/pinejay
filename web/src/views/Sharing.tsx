import { Link2, Share2 } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api, ApiError } from "../api";
import { Ask, Dialog } from "../Dialog";
import { lang, t } from "../i18n";
import { copyText, selectElementText } from "../lib/copy";
import { go, useAsync } from "../lib/hooks";
import { isLanHost, isLoopbackHost, shareFullUrl } from "../lib/share";
import type { Album, Share } from "../types";

const formatDay = (iso: string) => new Date(iso).toLocaleDateString(lang === "zh" ? "zh-CN" : "en");

export async function copyShareUrl(urlPath: string, fallbackEl?: HTMLElement | null): Promise<boolean> {
  const full = shareFullUrl(urlPath);
  const ok = await copyText(full, fallbackEl);
  toast.dismiss();
  if (!ok) {
    toast(t.copyManual);
    return false;
  }
  if (isLoopbackHost(location.hostname)) toast(t.shareCopiedLoopback);
  else if (isLanHost(location.hostname)) toast(t.shareCopiedLan);
  else toast(t.shareCopied);
  return true;
}

function ShareExpiry({ share }: { share: Share }) {
  return <span>{share.expires_at ? t.shareExpiresAt(formatDay(share.expires_at)) : t.shareForever}</span>;
}

/** 相册页点击“分享”弹出的窗口：生成新链接，并列出这本相册当前所有有效分享。 */
export function ShareAlbumDialog({ album, onClose, returnFocus }: { album: Album; onClose(): void; returnFocus?: HTMLElement | null }) {
  const { data, reload } = useAsync(() => api.albumShares(album.id), [album.id]);
  const [expiry, setExpiry] = useState<"7" | "30" | "never">("7");
  const [allowDownload, setAllowDownload] = useState(false);
  const [allowVideo, setAllowVideo] = useState(false);
  const [created, setCreated] = useState<Share | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const codeRefs = useRef<Map<number, HTMLElement>>(new Map());
  const list = created && !data?.shares.some(x => x.id === created.id)
    ? [created, ...(data?.shares ?? [])]
    : (data?.shares ?? []);
  const hiddenPhotos = created?.hidden_photos ?? data?.hidden_photos ?? 0;
  const hasVideos = Boolean(data?.has_videos);

  const create = async () => {
    setBusy(true);
    setError("");
    try {
      const days = expiry === "never" ? null : Number(expiry);
      const s = await api.createShare(album.id, days, allowDownload, hasVideos && (allowVideo || allowDownload));
      setCreated(s);
      reload();
      await new Promise<void>(resolve => requestAnimationFrame(() => resolve()));
      await copyShareUrl(s.url, codeRefs.current.get(s.id) ?? null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (s: Share) => {
    setError("");
    try {
      await api.deleteShare(s.id);
      if (created?.id === s.id) setCreated(null);
      reload();
      toast(t.shareRevoked);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return <Dialog title={t.shareAlbum} onClose={onClose} wide returnFocus={returnFocus}>
    <div className="grid gap-4">
      <div className="grid gap-1.5">
        <Label className="text-muted-foreground font-normal">{t.shareExpiry}</Label>
        <ToggleGroup type="single" variant="segmented" value={expiry} onValueChange={v => { if (v) setExpiry(v as "7" | "30" | "never"); }} aria-label={t.shareExpiry} className="w-full">
          <ToggleGroupItem value="7" className="flex-1">{t.shareDays(7)}</ToggleGroupItem>
          <ToggleGroupItem value="30" className="flex-1">{t.shareDays(30)}</ToggleGroupItem>
          <ToggleGroupItem value="never" className="flex-1">{t.shareForever}</ToggleGroupItem>
        </ToggleGroup>
      </div>
      {hasVideos && <label htmlFor="share-allow-video" className="flex items-start gap-2.5 text-[15px] cursor-pointer">
        <Checkbox id="share-allow-video" className="mt-0.5" checked={allowDownload || allowVideo} disabled={allowDownload} onCheckedChange={v => setAllowVideo(v === true)} />
        <span className="grid gap-0.5">
          <span>{t.shareAllowVideo}</span>
          <span className="soft small">{t.shareVideoWarn}</span>
        </span>
      </label>}
      <label htmlFor="share-allow-dl" className="flex items-start gap-2.5 text-[15px] cursor-pointer">
        <Checkbox id="share-allow-dl" className="mt-0.5" checked={allowDownload} onCheckedChange={v => setAllowDownload(v === true)} />
        <span className="grid gap-0.5">
          <span>{t.shareAllowDownload}</span>
          <span className="soft small">{t.shareDownloadWarn}</span>
        </span>
      </label>
      {hiddenPhotos > 0 && <p role="status" className="rounded-lg border border-guess/45 bg-guess/10 px-3 py-2 text-sm text-foreground">{t.shareHiddenNotice(hiddenPhotos)}</p>}
      <div>
        <Button disabled={busy} onClick={() => void create()}><Share2 className="size-4" />{t.shareCreate}</Button>
      </div>
      <ErrorMsg>{error}</ErrorMsg>
      {!!list.length && <div>
        <p className="text-sm font-medium mb-1">{t.shareListTitle}</p>
        <ul className="lines short">
          {list.map(s => <li key={s.id}>
            <div className="grow min-w-0">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <ShareExpiry share={s} />
                {s.allow_download && <Badge variant="secondary" className="font-normal">{t.shareDownloadBadge}</Badge>}
                {!s.allow_download && s.allow_video && <Badge variant="secondary" className="font-normal">{t.shareVideoBadge}</Badge>}
              </div>
              <code ref={el => { if (el) codeRefs.current.set(s.id, el); else codeRefs.current.delete(s.id); }} className="soft path block">{shareFullUrl(s.url)}</code>
            </div>
            <Button variant="secondary" size="sm" onClick={() => void copyShareUrl(s.url, codeRefs.current.get(s.id) ?? null)}>{t.shareCopy}</Button>
            <Button variant="secondary" size="sm" onClick={() => void revoke(s)}>{t.shareRevoke}</Button>
          </li>)}
        </ul>
      </div>}
    </div>
    <DialogFooter className="mt-5"><Button variant="secondary" onClick={onClose}>{t.done}</Button></DialogFooter>
  </Dialog>;
}

/** 设置里的“家人与分享”一节：NAS 密码版管理家人密码；所有版本都能查看和收回有效分享链接。 */
export function FamilyAndSharesSection({ mode }: { mode: string }) {
  const isPassword = mode === "password";
  const { data: fam, reload: reloadFam } = useAsync(() => isPassword ? api.familyPassword() : Promise.resolve(null), [isPassword]);
  const { data: shareList, reload: reloadShares } = useAsync(() => api.shares(), []);
  const [editingPw, setEditingPw] = useState(false);
  const [disablingPw, setDisablingPw] = useState(false);
  const [pw, setPw] = useState("");
  const [pwError, setPwError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [manualCopyId, setManualCopyId] = useState<number | null>(null);
  const codeRefs = useRef<Map<number, HTMLElement>>(new Map());

  const savePw = async () => {
    setBusy(true);
    setPwError("");
    try {
      await api.setFamilyPassword(pw);
      setEditingPw(false);
      setPw("");
      reloadFam();
      toast(t.familyPasswordSaved);
    } catch (e) {
      const a = e as ApiError;
      setPwError(a.code === "same_password" ? t.familyPasswordSame : a.code === "weak_password" ? t.familyPasswordWeak : a.message);
    } finally {
      setBusy(false);
    }
  };

  const disablePw = async () => {
    setDisablingPw(false);
    setError("");
    try {
      await api.disableFamilyPassword();
      reloadFam();
      toast(t.familyPasswordDisabled);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const revoke = async (s: Share) => {
    setError("");
    try {
      await api.deleteShare(s.id);
      reloadShares();
      toast(t.shareRevoked);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return <section id="set-family" className="set">
    <h2>{isPassword ? t.familyAndShares : t.shareListTitle}</h2>
    <div className="set-body">
      {isPassword && <div className="mb-6">
        <h3 className="text-[16px] font-semibold">{t.familyPassword}</h3>
        <p className="soft mt-1">{t.familyPasswordHint}</p>
        <p className="mt-2 text-sm">{fam?.enabled ? t.familyPasswordOn : t.familyPasswordOff}</p>
        <div className="acts">
          <Button variant={fam?.enabled ? "secondary" : "default"} onClick={() => { setPw(""); setPwError(""); setEditingPw(true); }}>
            {fam?.enabled ? t.familyPasswordChange : t.familyPasswordSet}
          </Button>
          {fam?.enabled && <Button variant="secondary" onClick={() => setDisablingPw(true)}>{t.familyPasswordDisable}</Button>}
        </div>
      </div>}

      <div>
        {isPassword && <h3 className="text-[16px] font-semibold">{t.shareListTitle}</h3>}
        {shareList && !shareList.length && <p className="soft mt-1">{t.shareListEmpty}</p>}
        {!!shareList?.length && <ul className="lines">
          {shareList.map(s => <li key={s.id}>
            <Link2 className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <div className="grow min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="link" className="h-auto p-0 text-[15px] font-semibold" onClick={() => go(`/albums/${s.album_id}`)}>{s.album_title}</Button>
                {s.allow_download && <Badge variant="secondary" className="font-normal">{t.shareDownloadBadge}</Badge>}
                {!s.allow_download && s.allow_video && <Badge variant="secondary" className="font-normal">{t.shareVideoBadge}</Badge>}
              </div>
              <span className="soft"><ShareExpiry share={s} /></span>
              {manualCopyId === s.id && <code ref={el => { if (el) codeRefs.current.set(s.id, el); else codeRefs.current.delete(s.id); }} className="soft path block">{shareFullUrl(s.url)}</code>}
            </div>
            <Button variant="secondary" size="sm" onClick={async () => {
              const ok = await copyShareUrl(s.url, codeRefs.current.get(s.id) ?? null);
              if (!ok) {
                setManualCopyId(s.id);
                requestAnimationFrame(() => selectElementText(codeRefs.current.get(s.id)));
              }
            }}>{t.shareCopy}</Button>
            <Button variant="secondary" size="sm" onClick={() => void revoke(s)}>{t.shareRevoke}</Button>
          </li>)}
        </ul>}
      </div>
      <ErrorMsg>{error}</ErrorMsg>
    </div>

    {editingPw && <Dialog title={fam?.enabled ? t.familyPasswordChange : t.familyPasswordSet} onClose={() => setEditingPw(false)}>
      <form onSubmit={e => { e.preventDefault(); void savePw(); }}>
        <Label htmlFor="family-pw-input" className="mb-1.5 block text-muted-foreground font-normal">{t.password}</Label>
        <Input id="family-pw-input" type="password" autoComplete="new-password" placeholder={t.familyPasswordPlaceholder} value={pw} onChange={e => setPw(e.target.value)} autoFocus required minLength={8} />
        <ErrorMsg>{pwError}</ErrorMsg>
        <DialogFooter className="mt-5">
          <Button type="button" variant="secondary" onClick={() => setEditingPw(false)}>{t.cancel}</Button>
          <Button type="submit" disabled={busy || pw.length < 8}>{t.save}</Button>
        </DialogFooter>
      </form>
    </Dialog>}

    {disablingPw && <Ask title={t.familyPasswordDisable} text={t.familyPasswordDisableAsk} yes={t.familyPasswordDisable} onNo={() => setDisablingPw(false)} onYes={() => void disablePw()} />}
  </section>;
}

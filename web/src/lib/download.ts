import { toast } from "sonner";
import { signedOut } from "../api";
import { t } from "../i18n";

/** 按错误码给出当前语言的提示，避免英文界面弹出服务端中文兜底文案。 */
const downloadErrorText = (code?: string) => {
  if (code === "not_ready") return t.downloadEditedNotReady;
  if (code === "folder_offline") return t.downloadOffline;
  if (code === "file_missing" || code === "not_found") return t.downloadMissing;
  if (code === "file_changed") return t.downloadChanged;
  if (code === "path_not_allowed") return t.downloadForbidden;
  if (code === "render_failed") return t.adjustedFailed;
  return t.downloadFailed;
};

export async function showDownloadError(res: Response) {
  const body = await res.json().catch(() => null);
  const code = body?.error?.code as string | undefined;
  if (res.status === 401 && code === "not_authenticated") signedOut.dispatchEvent(new Event("change"));
  else toast.error(downloadErrorText(code));
}

export function saveAs(url: string, name: string) {
  const a = document.createElement("a");
  a.href = url;
  a.setAttribute("download", name);
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** 先用 HEAD 确认文件可读再交给浏览器流式下载，既不把大文件读进内存，也能在文件变动或断连时弹出对应语言提示。 */
export async function downloadUrl(url: string) {
  try {
    const r = await fetch(url, { method: "HEAD", credentials: "same-origin" });
    if (!r.ok) return void await showDownloadError(await fetch(url, { credentials: "same-origin" }));
    saveAs(url, "");
  } catch {
    toast.error(t.downloadFailed);
  }
}

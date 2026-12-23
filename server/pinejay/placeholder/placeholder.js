const $ = (id) => document.getElementById(id);
let cursor = null;

async function api(path, options = {}) {
  const response = await fetch("/api/v1" + path, {
    ...options,
    headers: options.body ? { "Content-Type": "application/json" } : {},
  });
  const data = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(data.error.message);
  return data;
}

async function load() {
  const page = await api("/photos?limit=60" + (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""));
  for (const photo of page.photos) {
    if (!photo.thumb_url) continue;
    const img = new Image();
    img.loading = "lazy";
    img.src = photo.thumb_url;
    img.alt = photo.description || photo.taken.at;
    $("grid").append(img);
  }
  if (page.total !== undefined) $("status").textContent = `共 ${page.total} 张`;
  cursor = page.next_cursor;
  $("more").hidden = !cursor;
}

async function start() {
  const session = await api("/session");
  $("login").hidden = session.authenticated;
  if (!session.authenticated) return;
  $("folder").hidden = false;
  await load();
}

function onSubmit(id, action) {
  $(id).addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await action(event.target.querySelector("input").value);
    } catch (error) {
      $("status").textContent = error.message;
    }
  });
}

onSubmit("login", async (password) => {
  await api("/session", { method: "POST", body: JSON.stringify({ password }) });
  await start();
});
onSubmit("folder", async (path) => {
  await api("/folders", { method: "POST", body: JSON.stringify({ path }) });
  $("status").textContent = "已添加，整理好后刷新页面查看";
});
$("more").addEventListener("click", load);
start().catch((error) => ($("status").textContent = error.message));

try {
  var r = document.documentElement.dataset;
  var l = localStorage.getItem("look");
  r.look = l === "calendar" ? "calendar" : "tabs";
  var t = localStorage.getItem("theme");
  r.theme = t === "dark" || (t !== "light" && matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
  var p = localStorage.getItem("palette");
  if (p) r.palette = p;
} catch {}

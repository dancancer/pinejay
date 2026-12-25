var r = document.documentElement.dataset;
r.look = "tabs";
r.theme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
try {
  var l = localStorage.getItem("look");
  if (l === "calendar" || l === "tabs") r.look = l;
  if (!location.pathname.startsWith("/s/")) {
    var t = localStorage.getItem("theme");
    if (t === "dark" || t === "light") r.theme = t;
    var p = localStorage.getItem("palette");
    if (p) r.palette = p;
  }
} catch {}
var tc = document.querySelector('meta[name="theme-color"]');
if (tc) tc.content = r.theme === "dark" ? (r.look === "calendar" ? "#121417" : "#131416") : "#ffffff";
var title = document.querySelector('meta[name="apple-mobile-web-app-title"]');
if (title && !navigator.language.toLowerCase().startsWith("zh")) title.content = "Pinejay";

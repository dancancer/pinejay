var r = document.documentElement.dataset;
r.look = "wing";
r.theme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
try {
  var l = localStorage.getItem("look");
  if (l === "wing" || l === "calendar" || l === "tabs") r.look = l;
  if (!location.pathname.startsWith("/s/")) {
    var t = localStorage.getItem("theme");
    if (t === "dark" || t === "light") r.theme = t;
    var p = localStorage.getItem("palette");
    if (p) r.palette = p;
  }
} catch {}
var tc = document.querySelector('meta[name="theme-color"]');
if (tc) tc.content = r.look === "wing" ? (r.theme === "dark" ? "#242424" : "#f3f3f3") : r.theme === "dark" ? (r.look === "calendar" ? "#121417" : "#131416") : "#ffffff";

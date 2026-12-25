import { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import "./looks/tabs.css";
import "./looks/calendar.css";

const isShare = location.pathname.startsWith("/s/");
const shareToken = /^\/s\/([A-Za-z0-9_-]+)\/?$/.exec(location.pathname)?.[1] ?? null;
const Entry = isShare
  ? lazy(() => import("./SharedAlbum").then(m => ({ default: () => <m.SharedAlbum token={shareToken} /> })))
  : lazy(() => import("./App").then(m => ({ default: m.App })));

createRoot(document.getElementById("root")!).render(<Suspense><Entry /></Suspense>);

import { createRoot } from "react-dom/client";
import { SharedAlbum } from "./SharedAlbum";
import "./styles.css";
import "./looks/wing.css";
import "./looks/tabs.css";
import "./looks/calendar.css";

const shareToken = /^\/s\/([A-Za-z0-9_-]+)\/?$/.exec(location.pathname)?.[1] ?? null;
createRoot(document.getElementById("root")!).render(<SharedAlbum token={shareToken} />);

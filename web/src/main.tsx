import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";
import "./looks/wing.css";
import "./looks/tabs.css";
import "./looks/calendar.css";

createRoot(document.getElementById("root")!).render(<App />);

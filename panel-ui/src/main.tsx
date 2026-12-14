import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { applyEmbed } from "./lib/embed";
import "./index.css";

applyEmbed();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter basename="/panel">
      <App />
    </BrowserRouter>
  </StrictMode>,
);

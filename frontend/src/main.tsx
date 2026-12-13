import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { ensureAwake } from "./api/wake";
import { AppRoutes, Providers } from "./App";
import { WakeBanner } from "./components/WakeBanner";
import "./index.css";

void ensureAwake(); // start waking the server while the visitor is still reading

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <WakeBanner />
    <BrowserRouter>
      <Providers>
        <AppRoutes />
      </Providers>
    </BrowserRouter>
  </StrictMode>,
);

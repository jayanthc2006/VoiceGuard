import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { AppRoutes } from "./App";
import { AppRuntimeProvider } from "./context/AppRuntimeContext";
import "./styles/tokens.css";
import "./styles/global.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AppRuntimeProvider>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </AppRuntimeProvider>
  </StrictMode>
);

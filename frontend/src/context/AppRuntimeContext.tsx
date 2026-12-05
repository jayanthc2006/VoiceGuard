import type { ReactNode } from "react";
import { voiceguardApi, type VoiceGuardApiClient } from "../api/voiceguardApi";
import { appConfig, type FrontendConfig } from "../config/env";
import { AppRuntimeContext } from "./runtimeContext";

export interface AppRuntimeProviderProps {
  api?: VoiceGuardApiClient;
  config?: FrontendConfig;
  children: ReactNode;
}

export function AppRuntimeProvider({
  api = voiceguardApi,
  config = appConfig,
  children,
}: AppRuntimeProviderProps) {
  return (
    <AppRuntimeContext.Provider value={{ api, config }}>
      {children}
    </AppRuntimeContext.Provider>
  );
}

import { createContext, useContext } from "react";
import { voiceguardApi, type VoiceGuardApiClient } from "../api/voiceguardApi";
import { appConfig, type FrontendConfig } from "../config/env";

export interface AppRuntimeContextValue {
  api: VoiceGuardApiClient;
  config: FrontendConfig;
}

export const AppRuntimeContext = createContext<AppRuntimeContextValue>({
  api: voiceguardApi,
  config: appConfig,
});

export function useAppRuntime(): AppRuntimeContextValue {
  return useContext(AppRuntimeContext);
}

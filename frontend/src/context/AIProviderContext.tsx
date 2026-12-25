import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import api from "../lib/api";

export interface AIProviderContextValue {
  provider: "gemini";
  providerLabel: "Gemini";
  model: string | null;
  fallbackChain: string[];
  status: "checking" | "connected" | "unavailable";
  refresh: () => Promise<void>;
}

const DEFAULT_VALUE: AIProviderContextValue = {
  provider: "gemini",
  providerLabel: "Gemini",
  model: null,
  fallbackChain: [],
  status: "checking",
  refresh: async () => {},
};

const AIProviderContext = createContext<AIProviderContextValue>(DEFAULT_VALUE);

export function AIProviderProvider({ children }: { children: ReactNode }) {
  const [model, setModel] = useState<string | null>(null);
  const [fallbackChain, setFallbackChain] = useState<string[]>([]);
  const [status, setStatus] = useState<"checking" | "connected" | "unavailable">("checking");

  const refresh = useCallback(async () => {
    try {
      const res = await api.getHealth();
      if (res.data) {
        setModel(res.data.ai_model ?? null);
        setFallbackChain(res.data.ai_fallback_chain ?? []);
        setStatus(res.data.ai === "connected" ? "connected" : "unavailable");
      } else {
        setStatus("unavailable");
      }
    } catch {
      setStatus("unavailable");
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <AIProviderContext.Provider
      value={{
        provider: "gemini",
        providerLabel: "Gemini",
        model,
        fallbackChain,
        status,
        refresh,
      }}
    >
      {children}
    </AIProviderContext.Provider>
  );
}

export function useAIProvider(): AIProviderContextValue {
  return useContext(AIProviderContext);
}

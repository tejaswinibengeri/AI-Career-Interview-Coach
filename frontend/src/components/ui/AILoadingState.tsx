import { useEffect, useState } from "react";
import { useAIProvider } from "../../context/AIProviderContext";

interface AILoadingStateProps {
  title?: string;
  subtitle?: string;
  steps?: string[];
  compact?: boolean;
  overlay?: boolean;
}

export default function AILoadingState({
  title = "AI Engine Active",
  subtitle = "Generating your personalized response — please stay on this page.",
  steps,
  compact = false,
  overlay = false,
}: AILoadingStateProps) {
  const { providerLabel, model } = useAIProvider();
  const effectiveSteps =
    steps && steps.length > 0
      ? steps
      : [
          `Connecting to ${providerLabel} reasoning engine...`,
          "Analyzing your context and prompt...",
          "Generating tailored structured output...",
          "Verifying quality and finalizing...",
        ];

  const [currentStep, setCurrentStep] = useState(0);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  useEffect(() => {
    setCurrentStep(0);
    if (effectiveSteps.length <= 1) return;

    const interval = setInterval(() => {
      setCurrentStep((prev) => (prev + 1) % effectiveSteps.length);
    }, 1800);

    return () => clearInterval(interval);
  }, [effectiveSteps.length]);

  useEffect(() => {
    setElapsedSeconds(0);
    const timer = setInterval(() => {
      setElapsedSeconds((prev) => prev + 1);
    }, 1000);

    return () => clearInterval(timer);
  }, []);

  const slowMessage =
    elapsedSeconds >= 20
      ? "Still running — automatically trying backup AI models if needed so your request completes."
      : elapsedSeconds >= 8
        ? "Still working — complex AI generation can take a little longer. Your page is not frozen."
        : null;

  const card = (
    <div
      role="status"
      aria-live="polite"
      aria-busy="true"
      className={`relative overflow-hidden rounded-2xl bg-surface-900 border border-brand-500/35 text-center shadow-2xl shadow-brand-500/15 animate-fade-in ${
        compact ? "p-6 space-y-4 my-2" : "p-8 sm:p-12 space-y-6 my-6"
      } ${overlay ? "w-full max-w-lg mx-4 my-0" : ""}`}
    >
      {/* Ambient Background Glow */}
      <div className="absolute inset-0 bg-gradient-to-tr from-brand-600/12 via-purple-600/8 to-cyan-500/5 pointer-events-none" />
      <div className="absolute -top-20 -left-20 w-44 h-44 bg-brand-500/20 rounded-full blur-3xl animate-pulse" />
      <div className="absolute -bottom-20 -right-20 w-44 h-44 bg-purple-500/20 rounded-full blur-3xl animate-pulse" />

      {/* Dual Orbital Ring + Glowing AI Core */}
      <div
        className={`relative mx-auto flex items-center justify-center ${
          compact ? "w-16 h-16" : "w-24 h-24"
        }`}
      >
        <div className="absolute inset-0 rounded-full border-2 border-brand-500/20 border-t-brand-400 border-r-purple-400 animate-orbit-slow" />
        <div
          className={`absolute rounded-full border-2 border-purple-500/15 border-b-cyan-400 border-l-emerald-400 animate-orbit-reverse ${
            compact ? "inset-2" : "inset-2.5"
          }`}
        />
        <div
          className={`absolute rounded-full bg-gradient-to-r from-brand-500/25 to-purple-500/25 animate-ping ${
            compact ? "inset-3" : "inset-4"
          }`}
        />
        <div
          className={`relative rounded-full bg-gradient-to-tr from-brand-600 via-purple-600 to-cyan-500 border border-white/25 shadow-lg shadow-brand-500/40 flex items-center justify-center ${
            compact ? "w-9 h-9 text-base" : "w-12 h-12 text-2xl"
          }`}
        >
          <span className="animate-pulse">✨</span>
        </div>
      </div>

      {/* Active Provider Pill */}
      <div className="relative z-10 flex justify-center">
        <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-brand-500/15 border border-brand-500/30 text-[10px] font-bold uppercase tracking-wider text-brand-300">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
          <span>{providerLabel} AI</span>
          {model && <span className="font-mono text-surface-200/70 normal-case">· {model}</span>}
        </span>
      </div>

      {/* Heading & Animated Dots */}
      <div className="space-y-1.5 relative z-10 max-w-md mx-auto">
        <h3
          className={`font-extrabold text-white tracking-tight flex items-center justify-center gap-2 flex-wrap ${
            compact ? "text-base" : "text-xl"
          }`}
        >
          <span>{title}</span>
          <span className="inline-flex items-center gap-1" aria-hidden="true">
            <span className="w-1.5 h-1.5 rounded-full bg-brand-400 animate-bounce [animation-delay:0ms]" />
            <span className="w-1.5 h-1.5 rounded-full bg-purple-400 animate-bounce [animation-delay:150ms]" />
            <span className="w-1.5 h-1.5 rounded-full bg-cyan-400 animate-bounce [animation-delay:300ms]" />
          </span>
        </h3>
        <p className="text-xs text-surface-200/75 leading-relaxed">{subtitle}</p>
      </div>

      {/* Sliding Shimmer Progress Bar + Step Ticker */}
      <div className="relative z-10 max-w-sm mx-auto space-y-3">
        <div className="relative h-2 w-full bg-surface-800 rounded-full overflow-hidden border border-white/10">
          <div className="h-full w-2/5 rounded-full bg-gradient-to-r from-brand-500 via-purple-400 to-cyan-400 animate-shimmer-slide" />
        </div>

        <div className="min-h-[28px] text-xs font-mono text-brand-300 font-semibold flex items-center justify-center gap-2 bg-surface-800/85 px-3 py-1.5 rounded-xl border border-brand-500/25 shadow-inner">
          <span className="inline-block w-2 h-2 rounded-full bg-emerald-400 animate-ping shrink-0" />
          <span className="truncate">{effectiveSteps[currentStep]}</span>
        </div>

        {/* Step Indicator Dots & Elapsed Counter */}
        <div className="flex items-center justify-between text-[11px] text-surface-200/55 px-1">
          <div className="flex items-center gap-1.5" aria-hidden="true">
            {effectiveSteps.map((_, idx) => (
              <span
                key={idx}
                className={`h-1.5 rounded-full transition-all duration-300 ${
                  idx === currentStep
                    ? "w-4 bg-brand-400"
                    : "w-1.5 bg-surface-700"
                }`}
              />
            ))}
          </div>
          <span className="font-mono tabular-nums text-surface-200/70">
            Elapsed: {elapsedSeconds}s
          </span>
        </div>

        {slowMessage && (
          <p className="text-[11px] text-amber-300/90 bg-amber-500/10 border border-amber-500/25 rounded-xl px-3 py-2 animate-fade-in">
            {slowMessage}
          </p>
        )}
      </div>
    </div>
  );

  if (overlay) {
    return (
      <div className="fixed inset-0 z-[70] flex items-center justify-center bg-surface-950/75 backdrop-blur-md animate-fade-in">
        {card}
      </div>
    );
  }

  return card;
}

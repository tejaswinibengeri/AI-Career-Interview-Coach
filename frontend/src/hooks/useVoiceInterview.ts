import { useEffect, useRef, useState } from "react";
import api, { APIError } from "../lib/api";

// Web Speech API type definitions for SpeechRecognition
interface SpeechRecognitionErrorEvent extends Event {
  error: string;
  message?: string;
}

interface SpeechRecognitionEvent extends Event {
  resultIndex: number;
  results: SpeechRecognitionResultList;
}

interface IWindow extends Window {
  SpeechRecognition?: any;
  webkitSpeechRecognition?: any;
  AudioContext?: typeof AudioContext;
  webkitAudioContext?: typeof AudioContext;
}

export interface StartListeningOptions {
  silenceTimeoutMs?: number;
  onSilenceAutoSubmit?: (finalText: string) => void;
}

export function useVoiceInterview() {
  const [isVoiceSupported, setIsVoiceSupported] = useState<boolean>(false);
  const [isSpeechRecognitionSupported, setIsSpeechRecognitionSupported] = useState<boolean>(false);
  const [isSpeechSynthesisSupported, setIsSpeechSynthesisSupported] = useState<boolean>(false);
  const [isSpeaking, setIsSpeaking] = useState<boolean>(false);
  const [isListening, setIsListening] = useState<boolean>(false);
  const [isTranscribing, setIsTranscribing] = useState<boolean>(false);
  const [recordingMode, setRecordingMode] = useState<"browser" | "gemini">("browser");
  const [silenceCountdown, setSilenceCountdown] = useState<number | null>(null);
  const [micPermission, setMicPermission] = useState<"granted" | "denied" | "prompt" | "unsupported">("prompt");
  const [transcript, setTranscript] = useState<string>("");
  const [voiceError, setVoiceError] = useState<string | null>(null);

  const recognitionRef = useRef<any>(null);
  const utteranceRef = useRef<SpeechSynthesisUtterance | null>(null);
  const speakTimerRef = useRef<number | null>(null);
  const restartTimerRef = useRef<number | null>(null);
  const manualStopRef = useRef<boolean>(false);
  const hadErrorRef = useRef<boolean>(false);
  const accumulatedFinalRef = useRef<string>("");
  const latestFullTextRef = useRef<string>("");
  const initialTextRef = useRef<string>("");
  const onTranscriptCallbackRef = useRef<((text: string) => void) | undefined>(undefined);
  const restartCountRef = useRef<number>(0);
  const lastRestartAtRef = useRef<number>(0);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const preferServerSTTRef = useRef<boolean>(false);
  const skipTranscribeRef = useRef<boolean>(false);
  const silenceOptionsRef = useRef<StartListeningOptions | undefined>(undefined);
  const silenceIntervalRef = useRef<number | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const lastSpeechAtRef = useRef<number>(0);
  const hasSpokenInSessionRef = useRef<boolean>(false);
  const autoSubmitTriggeredRef = useRef<boolean>(false);

  const stopSilenceMonitor = () => {
    if (silenceIntervalRef.current !== null) {
      window.clearInterval(silenceIntervalRef.current);
      silenceIntervalRef.current = null;
    }
    if (audioContextRef.current) {
      const ctx = audioContextRef.current;
      audioContextRef.current = null;
      try {
        void ctx.close();
      } catch {
        // Ignore close errors
      }
    }
    setSilenceCountdown(null);
  };

  const startSilenceMonitor = (stream?: MediaStream) => {
    stopSilenceMonitor();
    const timeoutMs = silenceOptionsRef.current?.silenceTimeoutMs;
    if (!timeoutMs || timeoutMs <= 0) return;

    hasSpokenInSessionRef.current = false;
    lastSpeechAtRef.current = Date.now();
    autoSubmitTriggeredRef.current = false;

    let analyser: AnalyserNode | null = null;
    let timeDomainData: Uint8Array<ArrayBuffer> | null = null;

    if (stream) {
      const win = window as IWindow;
      const AudioCtx = win.AudioContext || win.webkitAudioContext;
      if (AudioCtx) {
        try {
          const ctx = new AudioCtx();
          const source = ctx.createMediaStreamSource(stream);
          analyser = ctx.createAnalyser();
          analyser.fftSize = 1024;
          source.connect(analyser);
          timeDomainData = new Uint8Array(new ArrayBuffer(analyser.fftSize));
          audioContextRef.current = ctx;
        } catch {
          analyser = null;
          timeDomainData = null;
        }
      }
    }

    silenceIntervalRef.current = window.setInterval(() => {
      if (manualStopRef.current || hadErrorRef.current || autoSubmitTriggeredRef.current) {
        stopSilenceMonitor();
        return;
      }

      if (analyser && timeDomainData) {
        analyser.getByteTimeDomainData(timeDomainData);
        let sumSquares = 0;
        for (let i = 0; i < timeDomainData.length; i++) {
          const normalized = (timeDomainData[i] - 128) / 128;
          sumSquares += normalized * normalized;
        }
        const rms = Math.sqrt(sumSquares / timeDomainData.length);
        if (rms > 0.015) {
          hasSpokenInSessionRef.current = true;
          lastSpeechAtRef.current = Date.now();
          setSilenceCountdown(null);
          return;
        }
      }

      if (!hasSpokenInSessionRef.current) return;

      const silentMs = Date.now() - lastSpeechAtRef.current;
      if (silentMs >= timeoutMs) {
        const autoSubmitCb = silenceOptionsRef.current?.onSilenceAutoSubmit;
        const isGeminiRecorder = !!(
          mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive"
        );
        const capturedText = latestFullTextRef.current;
        autoSubmitTriggeredRef.current = true;
        stopSilenceMonitor();
        stopListening();
        // In Gemini MediaRecorder mode, auto-submit runs after transcription resolves in onstop
        if (!isGeminiRecorder && autoSubmitCb) {
          autoSubmitCb(capturedText);
        }
      } else if (silentMs >= 2000) {
        setSilenceCountdown(Math.max(1, Math.ceil((timeoutMs - silentMs) / 1000)));
      }
    }, 200);
  };

  const stopMediaStream = () => {
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((track) => track.stop());
      mediaStreamRef.current = null;
    }
  };

  const stopAndDiscardMediaRecorder = () => {
    skipTranscribeRef.current = true;
    const recorder = mediaRecorderRef.current;
    mediaRecorderRef.current = null;
    if (recorder && recorder.state !== "inactive") {
      try {
        recorder.stop();
      } catch {
        // Ignore
      }
    }
    stopMediaStream();
    audioChunksRef.current = [];
  };

  useEffect(() => {
    const win = window as IWindow;
    const hasSpeechSynthesis = "speechSynthesis" in window;
    const hasBrowserSTT = !!(win.SpeechRecognition || win.webkitSpeechRecognition);
    const hasMediaRecorder =
      typeof MediaRecorder !== "undefined" &&
      !!(navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function");
    const hasSpeechRecognition = hasBrowserSTT || hasMediaRecorder;

    setIsSpeechSynthesisSupported(hasSpeechSynthesis);
    setIsSpeechRecognitionSupported(hasSpeechRecognition);
    setIsVoiceSupported(hasSpeechSynthesis || hasSpeechRecognition);

    if (!hasSpeechRecognition) {
      setMicPermission("unsupported");
    }

    return () => {
      manualStopRef.current = true;
      if (speakTimerRef.current !== null) {
        window.clearTimeout(speakTimerRef.current);
        speakTimerRef.current = null;
      }
      if (restartTimerRef.current !== null) {
        window.clearTimeout(restartTimerRef.current);
        restartTimerRef.current = null;
      }
      if ("speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
      utteranceRef.current = null;
      if (recognitionRef.current) {
        const old = recognitionRef.current;
        recognitionRef.current = null;
        old.onstart = null;
        old.onresult = null;
        old.onerror = null;
        old.onend = null;
        try {
          old.abort();
        } catch {
          // Ignore abort errors on unmount
        }
      }
      stopSilenceMonitor();
      stopAndDiscardMediaRecorder();
    };
  }, []);

  const detachAndStopRecognition = () => {
    if (restartTimerRef.current !== null) {
      window.clearTimeout(restartTimerRef.current);
      restartTimerRef.current = null;
    }
    if (recognitionRef.current) {
      const old = recognitionRef.current;
      recognitionRef.current = null;
      old.onstart = null;
      old.onresult = null;
      old.onerror = null;
      old.onend = null;
      try {
        old.abort();
      } catch {
        try {
          old.stop();
        } catch {
          // Ignore
        }
      }
    }
  };

  // 1. Text-to-Speech (TTS)
  const speakText = (text: string, onEnd?: () => void) => {
    if (!("speechSynthesis" in window)) {
      setVoiceError("Text-to-speech is not supported in this browser.");
      onEnd?.();
      return;
    }

    if (speakTimerRef.current !== null) {
      window.clearTimeout(speakTimerRef.current);
      speakTimerRef.current = null;
    }

    try {
      window.speechSynthesis.cancel(); // Stop any ongoing speech
      utteranceRef.current = null;

      speakTimerRef.current = window.setTimeout(() => {
        speakTimerRef.current = null;
        try {
          const utterance = new SpeechSynthesisUtterance(text);
          utterance.rate = 0.95;
          utterance.pitch = 1.0;

          const voices = window.speechSynthesis.getVoices();
          const preferredVoice =
            voices.find((v) => v.lang.toLowerCase().startsWith("en-") && /natural|google|samantha|microsoft/i.test(v.name)) ||
            voices.find((v) => v.lang.toLowerCase().startsWith("en-"));
          if (preferredVoice) {
            utterance.voice = preferredVoice;
          }

          utterance.onstart = () => {
            setIsSpeaking(true);
            setVoiceError(null);
          };

          utterance.onend = () => {
            if (utteranceRef.current === utterance) {
              utteranceRef.current = null;
            }
            setIsSpeaking(false);
            onEnd?.();
          };

          utterance.onerror = (e) => {
            if (utteranceRef.current === utterance) {
              utteranceRef.current = null;
            }
            setIsSpeaking(false);
            if (e.error === "interrupted" || e.error === "canceled") {
              return;
            }
            setVoiceError("Audio speech synthesis error: " + (e.error || "playback failed"));
          };

          utteranceRef.current = utterance;
          window.speechSynthesis.speak(utterance);
        } catch {
          utteranceRef.current = null;
          setIsSpeaking(false);
          onEnd?.();
        }
      }, 50);
    } catch {
      setIsSpeaking(false);
      onEnd?.();
    }
  };

  const stopSpeaking = () => {
    if (speakTimerRef.current !== null) {
      window.clearTimeout(speakTimerRef.current);
      speakTimerRef.current = null;
    }
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    utteranceRef.current = null;
    setIsSpeaking(false);
  };

  // Fallback Speech-to-Text via MediaRecorder + Backend Gemini Audio Transcription
  const startMediaRecorderPass = async (carryText: string) => {
    stopAndDiscardMediaRecorder();
    skipTranscribeRef.current = false;

    if (typeof MediaRecorder === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      setIsListening(false);
      setVoiceError("Audio recording is not supported in this browser. Please type your response.");
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaStreamRef.current = stream;
      setMicPermission("granted");

      const mimeTypes = [
        "audio/webm;codecs=opus",
        "audio/webm",
        "audio/ogg;codecs=opus",
        "audio/mp4",
      ];
      const chosenMime = mimeTypes.find((t) => MediaRecorder.isTypeSupported(t)) || "";
      const recorder = chosenMime
        ? new MediaRecorder(stream, { mimeType: chosenMime })
        : new MediaRecorder(stream);

      mediaRecorderRef.current = recorder;
      audioChunksRef.current = [];

      recorder.ondataavailable = (event: BlobEvent) => {
        if (event.data && event.data.size > 0) {
          audioChunksRef.current.push(event.data);
        }
      };

      recorder.onstop = async () => {
        const chunks = audioChunksRef.current;
        const mimeType = recorder.mimeType || chosenMime || "audio/webm";
        const shouldSkip = skipTranscribeRef.current;
        const shouldAutoSubmit = autoSubmitTriggeredRef.current;
        const autoSubmitCb = silenceOptionsRef.current?.onSilenceAutoSubmit;
        autoSubmitTriggeredRef.current = false;
        audioChunksRef.current = [];
        mediaRecorderRef.current = null;
        stopSilenceMonitor();
        stopMediaStream();

        setIsListening(false);
        if (shouldSkip) return;

        const blob = new Blob(chunks, { type: mimeType });
        if (!blob.size) {
          setVoiceError("No speech was captured. Please check your microphone and speak clearly, or type your response.");
          return;
        }

        setIsTranscribing(true);
        setVoiceError(null);
        try {
          const res = await api.transcribeInterviewAudio(blob);
          const spoken = (res.data?.transcript || "").trim();
          if (!spoken) {
            if (!carryText) {
              setVoiceError("No speech was captured. Please check your microphone and speak clearly, or type your response.");
            }
            return;
          }
          const combined = [carryText, spoken].filter(Boolean).join(" ");
          latestFullTextRef.current = combined;
          accumulatedFinalRef.current = combined;
          setTranscript(combined);
          if (onTranscriptCallbackRef.current) {
            onTranscriptCallbackRef.current(combined);
          }
          if (shouldAutoSubmit && autoSubmitCb) {
            autoSubmitCb(combined);
          }
        } catch (err) {
          if (err instanceof APIError) {
            setVoiceError(err.message);
          } else {
            setVoiceError("Failed to transcribe audio. Please try again or type your response.");
          }
        } finally {
          setIsTranscribing(false);
        }
      };

      recorder.start();
      setRecordingMode("gemini");
      setIsListening(true);
      setVoiceError(null);
      startSilenceMonitor(stream);
    } catch (err: any) {
      stopMediaStream();
      setIsListening(false);
      const errName = err?.name || "";
      if (errName === "NotAllowedError" || errName === "PermissionDeniedError") {
        setMicPermission("denied");
        setVoiceError("Microphone permission denied. Please grant microphone access in your browser or type your answer.");
      } else if (errName === "NotFoundError" || errName === "DevicesNotFoundError") {
        setVoiceError("No microphone was found on this device. Please connect a microphone or type your answer.");
      } else {
        setVoiceError("Unable to access your microphone. Please check that no other app is using it, or type your answer.");
      }
    }
  };

  // 2. Speech-to-Text (STT)
  const startListening = async (
    onTranscriptUpdate?: (text: string) => void,
    initialText = "",
    options?: StartListeningOptions
  ) => {
    setVoiceError(null);
    const win = window as IWindow;
    const SpeechRecognitionClass = win.SpeechRecognition || win.webkitSpeechRecognition;
    const hasMediaRecorder =
      typeof MediaRecorder !== "undefined" &&
      !!(navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function");

    if (!SpeechRecognitionClass && !hasMediaRecorder) {
      setMicPermission("unsupported");
      setVoiceError("Speech recognition is not supported in this browser. Please use Chrome/Edge or type your response.");
      return;
    }

    // Stop speaking if question audio is playing and clean up any prior recognition/recording
    stopSpeaking();
    stopSilenceMonitor();
    detachAndStopRecognition();
    stopAndDiscardMediaRecorder();

    if (!window.isSecureContext && !navigator.mediaDevices?.getUserMedia) {
      setIsListening(false);
      setVoiceError("Microphone access requires a secure origin (localhost or HTTPS). Please open the app over HTTPS/localhost or type your answer.");
      return;
    }

    const baseText = initialText.trim();
    manualStopRef.current = false;
    hadErrorRef.current = false;
    autoSubmitTriggeredRef.current = false;
    silenceOptionsRef.current = options;
    accumulatedFinalRef.current = baseText;
    latestFullTextRef.current = baseText;
    initialTextRef.current = baseText;
    onTranscriptCallbackRef.current = onTranscriptUpdate;
    restartCountRef.current = 0;
    lastRestartAtRef.current = 0;

    // Go straight to Gemini server STT when browser STT is unavailable or previously blocked by network
    if (!SpeechRecognitionClass || preferServerSTTRef.current) {
      await startMediaRecorderPass(baseText);
      return;
    }

    // Pre-check microphone availability and permission cleanly
    if (navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function") {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((track) => track.stop());
        setMicPermission("granted");
      } catch (err: any) {
        setIsListening(false);
        const errName = err?.name || "";
        if (errName === "NotAllowedError" || errName === "PermissionDeniedError") {
          setMicPermission("denied");
          setVoiceError("Microphone permission denied. Please grant microphone access in your browser or type your answer.");
        } else if (errName === "NotFoundError" || errName === "DevicesNotFoundError") {
          setVoiceError("No microphone was found on this device. Please connect a microphone or type your answer.");
        } else {
          setVoiceError("Unable to access your microphone. Please check that no other app is using it, or type your answer.");
        }
        return;
      }
    }

    const startSinglePass = (carryText: string) => {
      if (manualStopRef.current || hadErrorRef.current) return;

      const recognition = new SpeechRecognitionClass();
      recognitionRef.current = recognition;

      recognition.continuous = true;
      recognition.interimResults = true;
      recognition.maxAlternatives = 1;
      recognition.lang = navigator.language || "en-US";

      let passFinalText = "";

      recognition.onstart = () => {
        if (recognitionRef.current !== recognition) return;
        setRecordingMode("browser");
        setIsListening(true);
        setMicPermission("granted");
        if (silenceIntervalRef.current === null) {
          startSilenceMonitor();
        }
      };

      recognition.onresult = (event: SpeechRecognitionEvent) => {
        if (recognitionRef.current !== recognition) return;
        let interimText = "";
        let finalizedDelta = "";

        for (let i = event.resultIndex; i < event.results.length; i++) {
          const result = event.results[i];
          const chunk = result[0]?.transcript || "";
          if (result.isFinal) {
            finalizedDelta += chunk;
          } else {
            interimText += chunk;
          }
        }

        if (finalizedDelta.trim() || interimText.trim()) {
          hasSpokenInSessionRef.current = true;
          lastSpeechAtRef.current = Date.now();
          setSilenceCountdown(null);
        }

        if (finalizedDelta.trim()) {
          passFinalText = [passFinalText.trim(), finalizedDelta.trim()].filter(Boolean).join(" ");
          accumulatedFinalRef.current = [carryText, passFinalText].filter(Boolean).join(" ");
        }

        const combined = [carryText, passFinalText, interimText.trim()].filter(Boolean).join(" ");
        latestFullTextRef.current = combined;
        setTranscript(combined);
        if (onTranscriptCallbackRef.current) {
          onTranscriptCallbackRef.current(combined);
        }
      };

      recognition.onerror = (event: SpeechRecognitionErrorEvent) => {
        if (recognitionRef.current !== recognition) return;
        if (event.error === "aborted") return;
        if (event.error === "no-speech") {
          if (manualStopRef.current) setIsListening(false);
          return;
        }

        // Automatically switch to Gemini server-side STT if browser speech endpoint is blocked/unreachable
        if ((event.error === "network" || event.error === "service-not-allowed") && hasMediaRecorder) {
          preferServerSTTRef.current = true;
          detachAndStopRecognition();
          void startMediaRecorderPass(latestFullTextRef.current);
          return;
        }

        hadErrorRef.current = true;
        manualStopRef.current = true;
        setIsListening(false);
        if (event.error === "not-allowed" || event.error === "service-not-allowed") {
          setMicPermission("denied");
          setVoiceError("Microphone permission denied. Please grant microphone access in your browser or type your answer.");
        } else if (event.error === "audio-capture") {
          setVoiceError("No microphone detected or microphone is in use by another app.");
        } else if (event.error === "network") {
          setVoiceError("Speech recognition requires an active internet connection in Chrome/Edge (or try typing your answer).");
        } else {
          setVoiceError(`Speech recognition error: ${event.error}. Please try again or type your answer.`);
        }
      };

      recognition.onend = () => {
        if (recognitionRef.current !== recognition) return;

        if (!manualStopRef.current && !hadErrorRef.current) {
          const now = Date.now();
          if (now - lastRestartAtRef.current < 1000) {
            restartCountRef.current += 1;
          } else {
            restartCountRef.current = 0;
          }
          lastRestartAtRef.current = now;

          if (restartCountRef.current < 5) {
            const nextCarry = latestFullTextRef.current;
            restartTimerRef.current = window.setTimeout(() => {
              restartTimerRef.current = null;
              startSinglePass(nextCarry);
            }, 150);
            return;
          }
        }

        setIsListening(false);
        if (!hadErrorRef.current && latestFullTextRef.current === initialTextRef.current) {
          setVoiceError("No speech was captured. Please check your microphone and speak clearly, or type your response.");
        }
      };

      try {
        recognition.start();
      } catch (err: any) {
        hadErrorRef.current = true;
        manualStopRef.current = true;
        setIsListening(false);
        setVoiceError(err?.message || "Failed to initialize microphone.");
      }
    };

    startSinglePass(baseText);
  };

  const stopListening = () => {
    manualStopRef.current = true;
    stopSilenceMonitor();
    if (restartTimerRef.current !== null) {
      window.clearTimeout(restartTimerRef.current);
      restartTimerRef.current = null;
    }
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // Ignore
      }
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // Ignore
      }
      return;
    }
    setIsListening(false);
  };

  const cancelVoice = () => {
    stopSpeaking();
    manualStopRef.current = true;
    autoSubmitTriggeredRef.current = false;
    stopSilenceMonitor();
    detachAndStopRecognition();
    stopAndDiscardMediaRecorder();
    setIsListening(false);
    setIsTranscribing(false);
    setTranscript("");
    setVoiceError(null);
  };

  return {
    isVoiceSupported,
    isSpeechRecognitionSupported,
    isSpeechSynthesisSupported,
    isSpeaking,
    isListening,
    isTranscribing,
    recordingMode,
    silenceCountdown,
    micPermission,
    transcript,
    voiceError,
    setVoiceError,
    speakText,
    stopSpeaking,
    startListening,
    stopListening,
    cancelVoice,
  };
}

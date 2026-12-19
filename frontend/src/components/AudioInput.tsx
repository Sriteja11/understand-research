import React, { useState, useRef, useEffect, useCallback } from 'react';
import { Mic, Square, X, Loader2, Upload, Globe } from 'lucide-react';
import { AudioRecorder } from '../utils/audioRecorder';
import { transcribeAudio, getAudioStatus } from '../api/audio';
import { AudioTranscriptionResponse, AudioStatusResponse } from '../types';

interface AudioInputProps {
  onTranscription: (text: string, metadata: AudioTranscriptionResponse) => void;
  disabled?: boolean;
}

const LANGUAGE_NAMES: Record<string, string> = {
  en: 'English',
  de: 'German',
  fr: 'French',
  es: 'Spanish',
  it: 'Italian',
  nl: 'Dutch',
  pl: 'Polish',
};

const MAX_RECORDING_SECONDS = 30;

export const AudioInput: React.FC<AudioInputProps> = ({ onTranscription, disabled = false }) => {
  const [isRequestingPermission, setIsRequestingPermission] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [isProcessing, setIsProcessing] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [audioLevel, setAudioLevel] = useState(0);
  const [selectedLanguage, setSelectedLanguage] = useState<string>('');
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [status, setStatus] = useState<AudioStatusResponse | null>(null);
  const [showLanguageSelect, setShowLanguageSelect] = useState(false);

  const recorderRef = useRef<AudioRecorder | null>(null);
  const timerRef = useRef<number | null>(null);
  const levelIntervalRef = useRef<number | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const langPopoverRef = useRef<HTMLDivElement | null>(null);
  const isMountedRef = useRef(true);
  const isRecordingRef = useRef(false);
  const recordingAttemptRef = useRef(0);
  const transcribeAbortRef = useRef<AbortController | null>(null);

  const isAudioUnavailable = status !== null && !status.available;

  const clearTimers = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (levelIntervalRef.current !== null) {
      window.clearInterval(levelIntervalRef.current);
      levelIntervalRef.current = null;
    }
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    const controller = new AbortController();

    getAudioStatus(controller.signal)
      .then((st) => {
        if (isMountedRef.current) setStatus(st);
      })
      .catch(() => {
        // Optional feature; ignore unavailable/aborted status fetch
      });

    return () => {
      isMountedRef.current = false;
      recordingAttemptRef.current += 1;
      controller.abort();
      transcribeAbortRef.current?.abort();
      clearTimers();
      isRecordingRef.current = false;
      if (recorderRef.current) {
        recorderRef.current.cancel();
        recorderRef.current = null;
      }
    };
  }, [clearTimers]);

  useEffect(() => {
    if (!showLanguageSelect) return;
    const handleOutside = (e: MouseEvent) => {
      if (langPopoverRef.current && !langPopoverRef.current.contains(e.target as Node)) {
        setShowLanguageSelect(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, [showLanguageSelect]);

  const stopAndTranscribe = useCallback(async () => {
    if (!recorderRef.current || !isRecordingRef.current) return;

    isRecordingRef.current = false;
    clearTimers();

    const activeRecorder = recorderRef.current;
    recorderRef.current = null;

    setIsRecording(false);
    setIsProcessing(true);
    setErrorMsg(null);

    transcribeAbortRef.current?.abort();
    const controller = new AbortController();
    transcribeAbortRef.current = controller;

    try {
      const wavBlob = await activeRecorder.stop();
      if (!isMountedRef.current || controller.signal.aborted) return;

      const resp = await transcribeAudio(
        wavBlob,
        {
          language: selectedLanguage || undefined,
          wordTimestamps: true,
        },
        controller.signal
      );

      if (!isMountedRef.current || controller.signal.aborted) return;

      if (resp.silence || !resp.text.trim()) {
        setErrorMsg('No speech detected. Try speaking again.');
      } else {
        onTranscription(resp.text, resp);
      }
    } catch (err: unknown) {
      if (!isMountedRef.current || controller.signal.aborted) return;
      const msg = err instanceof Error ? err.message : 'Transcription failed.';
      setErrorMsg(msg || 'Transcription failed.');
    } finally {
      if (transcribeAbortRef.current === controller) {
        transcribeAbortRef.current = null;
      }
      if (isMountedRef.current) {
        setIsProcessing(false);
        setRecordingSeconds(0);
        setAudioLevel(0);
      }
    }
  }, [clearTimers, onTranscription, selectedLanguage]);

  // Automatically stop & transcribe cleanly when reaching the 30s Whistle cap
  useEffect(() => {
    if (isRecording && recordingSeconds >= MAX_RECORDING_SECONDS) {
      void stopAndTranscribe();
    }
  }, [isRecording, recordingSeconds, stopAndTranscribe]);

  const startRecording = async () => {
    if (disabled || isProcessing || isRequestingPermission || isRecordingRef.current) return;
    if (isAudioUnavailable) {
      setErrorMsg('Speech-to-text service is unavailable.');
      return;
    }

    setErrorMsg(null);
    setShowLanguageSelect(false);
    setIsRequestingPermission(true);

    const attemptId = ++recordingAttemptRef.current;
    const recorder = new AudioRecorder();
    recorderRef.current = recorder;

    try {
      await recorder.start();

      // Guard against unmount or cancel while getUserMedia permission prompt was pending
      if (!isMountedRef.current || attemptId !== recordingAttemptRef.current) {
        recorder.cancel();
        if (recorderRef.current === recorder) recorderRef.current = null;
        return;
      }

      isRecordingRef.current = true;
      setIsRequestingPermission(false);
      setIsRecording(true);
      setRecordingSeconds(0);

      timerRef.current = window.setInterval(() => {
        setRecordingSeconds((prev) => Math.min(MAX_RECORDING_SECONDS, prev + 1));
      }, 1000);

      levelIntervalRef.current = window.setInterval(() => {
        if (recorderRef.current && isRecordingRef.current) {
          setAudioLevel(recorderRef.current.getAudioLevel());
        }
      }, 100);
    } catch (err: unknown) {
      recorder.cancel();
      if (recorderRef.current === recorder) recorderRef.current = null;
      isRecordingRef.current = false;
      if (isMountedRef.current) {
        const msg = err instanceof Error ? err.message : 'Microphone access denied or unavailable.';
        setErrorMsg(msg || 'Microphone access denied or unavailable.');
        setIsRequestingPermission(false);
        setIsRecording(false);
      }
    }
  };

  const cancelRecording = () => {
    recordingAttemptRef.current += 1;
    isRecordingRef.current = false;
    clearTimers();

    if (recorderRef.current) {
      recorderRef.current.cancel();
      recorderRef.current = null;
    }

    setIsRequestingPermission(false);
    setIsRecording(false);
    setRecordingSeconds(0);
    setAudioLevel(0);
    setErrorMsg(null);
  };

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (isAudioUnavailable) {
      setErrorMsg('Speech-to-text service is unavailable.');
      if (fileInputRef.current) fileInputRef.current.value = '';
      return;
    }

    setIsProcessing(true);
    setErrorMsg(null);
    setShowLanguageSelect(false);

    transcribeAbortRef.current?.abort();
    const controller = new AbortController();
    transcribeAbortRef.current = controller;

    try {
      const resp = await transcribeAudio(
        file,
        {
          language: selectedLanguage || undefined,
          wordTimestamps: true,
        },
        controller.signal
      );

      if (!isMountedRef.current || controller.signal.aborted) return;

      if (resp.silence || !resp.text.trim()) {
        setErrorMsg('No speech found in audio file.');
      } else {
        onTranscription(resp.text, resp);
      }
    } catch (err: unknown) {
      if (!isMountedRef.current || controller.signal.aborted) return;
      const msg = err instanceof Error ? err.message : 'Failed to transcribe audio file.';
      setErrorMsg(msg || 'Failed to transcribe audio file.');
    } finally {
      if (transcribeAbortRef.current === controller) {
        transcribeAbortRef.current = null;
      }
      if (isMountedRef.current) {
        setIsProcessing(false);
        if (fileInputRef.current) fileInputRef.current.value = '';
      }
    }
  };

  return (
    <div className="relative flex items-center">
      <input
        ref={fileInputRef}
        type="file"
        accept=".wav,audio/wav"
        onChange={handleFileUpload}
        className="hidden"
      />

      {isRequestingPermission ? (
        <div className="flex items-center space-x-1.5 px-2.5 py-1.5 bg-amber-500/10 border border-amber-500/25 rounded-lg text-amber-700 dark:text-amber-300 text-xs animate-fadeIn">
          <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />
          <span className="text-[11px] font-medium whitespace-nowrap">Requesting microphone…</span>
          <button
            type="button"
            onClick={cancelRecording}
            className="p-0.5 hover:bg-amber-500/15 rounded text-amber-600 dark:text-amber-300 transition-colors"
            aria-label="Cancel microphone request"
            title="Cancel"
          >
            <X className="w-3 h-3" />
          </button>
        </div>
      ) : isRecording ? (
        <div className="flex items-center space-x-2 bg-rose-500/10 dark:bg-rose-500/15 border border-rose-500/30 rounded-lg px-2.5 py-1 text-xs text-rose-600 dark:text-rose-300 animate-fadeIn">
          <div className="relative flex items-center justify-center">
            <span
              className="w-2.5 h-2.5 rounded-full bg-rose-500 animate-ping absolute"
              style={{ opacity: 0.35 + audioLevel * 0.6 }}
            />
            <span className="w-2 h-2 rounded-full bg-rose-500" />
          </div>

          <span className="font-mono text-[11px] font-medium tabular-nums">
            0:{recordingSeconds < 10 ? `0${recordingSeconds}` : recordingSeconds}
          </span>

          <div className="hidden sm:flex items-center space-x-0.5 h-3.5">
            {[0.25, 0.55, 0.85, 0.45, 0.9, 0.6].map((scale, i) => (
              <div
                key={i}
                className="w-0.5 bg-rose-500 rounded-full transition-all duration-75"
                style={{
                  height: `${Math.max(3, Math.min(13, 3 + audioLevel * 14 * scale))}px`,
                }}
              />
            ))}
          </div>

          <button
            type="button"
            onClick={() => void stopAndTranscribe()}
            className="flex items-center space-x-1 px-2 py-1 bg-rose-600 hover:bg-rose-700 text-white rounded-md font-medium text-[11px] transition-colors"
            title="Finish recording"
          >
            <Square className="w-2.5 h-2.5 fill-current" />
            <span>Done</span>
          </button>

          <button
            type="button"
            onClick={cancelRecording}
            className="p-1 hover:bg-rose-500/15 rounded-md text-rose-500 transition-colors"
            aria-label="Cancel recording"
            title="Cancel"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      ) : isProcessing ? (
        <div className="flex items-center space-x-1.5 px-2.5 py-1.5 bg-indigo-500/10 border border-indigo-500/25 rounded-lg text-indigo-600 dark:text-indigo-300 text-xs animate-fadeIn">
          <Loader2 className="w-3.5 h-3.5 animate-spin" />
          <span className="text-[11px] font-medium hidden sm:inline">Transcribing…</span>
        </div>
      ) : (
        <div className="flex items-center space-x-0.5" ref={langPopoverRef}>
          <button
            type="button"
            onClick={() => void startRecording()}
            disabled={disabled || isAudioUnavailable}
            className="btn-ghost p-2 disabled:opacity-40 disabled:pointer-events-none"
            aria-label={isAudioUnavailable ? 'Voice input unavailable' : 'Voice input'}
            title={isAudioUnavailable ? 'Speech-to-text engine unavailable' : 'Speak query'}
          >
            <Mic className="w-4 h-4" />
          </button>

          <button
            type="button"
            onClick={() => setShowLanguageSelect((prev) => !prev)}
            disabled={disabled}
            className="btn-ghost px-1.5 py-1.5 text-[10px] font-mono uppercase tracking-wide disabled:opacity-40 disabled:pointer-events-none"
            aria-label="Voice options and audio upload"
            title="Speech language & WAV upload"
          >
            <Globe className="w-3 h-3 opacity-70" />
            <span className="hidden sm:inline">{selectedLanguage ? selectedLanguage : 'AUTO'}</span>
          </button>

          {showLanguageSelect && (
            <div className="absolute bottom-full mb-2 right-0 w-48 bg-white dark:bg-obsidian-850 border border-black/[0.08] dark:border-white/[0.1] rounded-xl shadow-xl p-1.5 text-xs z-50 animate-scaleUp">
              {isAudioUnavailable && (
                <div className="px-2.5 py-1.5 mb-1 rounded-lg bg-amber-500/10 text-amber-600 dark:text-amber-300 text-[11px] leading-snug">
                  Speech engine is unavailable in this environment.
                </div>
              )}

              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={isAudioUnavailable}
                className="w-full flex items-center space-x-2 px-2.5 py-1.5 rounded-lg text-zinc-700 dark:text-zinc-200 hover:bg-black/[0.04] dark:hover:bg-white/[0.06] disabled:opacity-40 disabled:pointer-events-none transition-colors text-left"
              >
                <Upload className="w-3.5 h-3.5 text-zinc-400" />
                <span>Upload .wav clip</span>
              </button>

              <div className="my-1 border-t border-black/[0.05] dark:border-white/[0.06]" />
              <div className="px-2 py-1 text-[10px] font-mono uppercase tracking-wider text-zinc-400">
                Speech Language
              </div>

              <button
                type="button"
                onClick={() => {
                  setSelectedLanguage('');
                  setShowLanguageSelect(false);
                }}
                className={`w-full text-left px-2.5 py-1 rounded-lg text-xs transition-colors ${
                  !selectedLanguage
                    ? 'bg-indigo-500/[0.12] text-indigo-600 dark:text-indigo-300 font-medium'
                    : 'hover:bg-black/[0.04] dark:hover:bg-white/[0.06] text-zinc-700 dark:text-zinc-300'
                }`}
              >
                Auto-detect
              </button>

              {status?.supported_languages?.map((lang) => (
                <button
                  key={lang}
                  type="button"
                  onClick={() => {
                    setSelectedLanguage(lang);
                    setShowLanguageSelect(false);
                  }}
                  className={`w-full text-left px-2.5 py-1 rounded-lg text-xs transition-colors ${
                    selectedLanguage === lang
                      ? 'bg-indigo-500/[0.12] text-indigo-600 dark:text-indigo-300 font-medium'
                      : 'hover:bg-black/[0.04] dark:hover:bg-white/[0.06] text-zinc-700 dark:text-zinc-300'
                  }`}
                >
                  {LANGUAGE_NAMES[lang] || lang}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {errorMsg && (
        <div className="absolute bottom-full mb-2 right-0 bg-zinc-900 dark:bg-white text-white dark:text-zinc-950 text-xs px-3 py-1.5 rounded-lg shadow-lg flex items-center space-x-2 z-50 whitespace-nowrap animate-fadeIn">
          <span className="w-1.5 h-1.5 rounded-full bg-rose-500" />
          <span>{errorMsg}</span>
          <button
            type="button"
            onClick={() => setErrorMsg(null)}
            className="opacity-70 hover:opacity-100"
            aria-label="Dismiss error"
          >
            <X className="w-3 h-3" />
          </button>
        </div>
      )}
    </div>
  );
};

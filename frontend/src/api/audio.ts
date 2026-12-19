import { AudioTranscriptionResponse, AudioStatusResponse } from '../types';
import { extractApiError } from './errors';

export interface TranscribeOptions {
  language?: string;
  keywords?: string[];
  wordTimestamps?: boolean;
}

export async function getAudioStatus(signal?: AbortSignal): Promise<AudioStatusResponse> {
  const res = await fetch('/audio/status', { signal });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to fetch audio engine status');
    throw new Error(msg);
  }
  return res.json();
}

export async function transcribeAudio(
  fileOrBlob: Blob | File,
  options?: TranscribeOptions,
  signal?: AbortSignal
): Promise<AudioTranscriptionResponse> {
  const formData = new FormData();

  const filename = fileOrBlob instanceof File ? fileOrBlob.name : 'audio_recording.wav';
  formData.append('file', fileOrBlob, filename);

  if (options?.language) {
    formData.append('language', options.language);
  }

  if (options?.keywords && options.keywords.length > 0) {
    formData.append('keywords', options.keywords.join(','));
  }

  if (options?.wordTimestamps) {
    formData.append('word_timestamps', 'true');
  }

  const res = await fetch('/audio/transcribe', {
    method: 'POST',
    body: formData,
    signal,
  });

  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to transcribe audio');
    throw new Error(msg);
  }

  return res.json();
}

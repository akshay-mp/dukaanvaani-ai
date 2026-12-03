let currentAudio: HTMLAudioElement | null = null;
let currentAudioUrl: string | null = null;

export function stopHumanVoice(): void {
  if (currentAudio) {
    try {
      currentAudio.pause();
      currentAudio.currentTime = 0;
    } catch {
      // Ignore
    }
    currentAudio = null;
  }
  if (currentAudioUrl) {
    URL.revokeObjectURL(currentAudioUrl);
    currentAudioUrl = null;
  }
  if (typeof window !== "undefined" && "speechSynthesis" in window) {
    window.speechSynthesis.cancel();
  }
}

export async function playHumanVoice(text: string): Promise<void> {
  if (!text.trim()) return;
  stopHumanVoice();

  try {
    const resp = await fetch("/api/voice/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (resp.status === 200) {
      const wavBlob = await resp.blob();
      if (wavBlob.size > 0) {
        const url = URL.createObjectURL(wavBlob);
        currentAudioUrl = url;
        const audio = new Audio(url);
        currentAudio = audio;
        await new Promise<void>((resolve) => {
          const cleanup = () => {
            if (currentAudioUrl === url) {
              URL.revokeObjectURL(url);
              currentAudioUrl = null;
            }
            if (currentAudio === audio) {
              currentAudio = null;
            }
            resolve();
          };
          audio.onended = cleanup;
          audio.onerror = cleanup;
          audio.play().catch(cleanup);
        });
        return;
      }
    }
  } catch {
    // Fall through to browser speechSynthesis fallback
  }

  if (typeof window !== "undefined" && "speechSynthesis" in window) {
    try {
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = "en-IN";
      utter.rate = 1.0;
      window.speechSynthesis.speak(utter);
    } catch {
      // Ignore
    }
  }
}

export async function transcribeAudioBlob(blob: Blob): Promise<string> {
  const form = new FormData();
  const ext = blob.type.includes("mp4") ? "mp4" : "webm";
  form.append("audio", blob, `recording.${ext}`);
  const resp = await fetch("/api/voice/transcribe", {
    method: "POST",
    body: form,
  });
  if (!resp.ok) {
    throw new Error("Audio transcription failed");
  }
  const data = (await resp.json()) as { transcript?: string };
  return (data.transcript || "").trim();
}

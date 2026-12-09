import io
from threading import Lock

from .config import Settings
from .domain import Emotion

TTS_REPO = "supertone-oss-archive/supertonic-3"
TTS_REVISION = "aafc6e32416a594460b32413efc49d7fe4ce6d46"
VOICE_PRESET = "F3"
DELIVERY: dict[Emotion, tuple[float, float, float]] = {
    # Speed, peak amplitude and pause after the phrase.
    "calm": (1.00, 0.79, 0.14),
    "concern": (0.87, 0.67, 0.26),
    "warm": (0.94, 0.76, 0.17),
    "joy": (1.10, 0.86, 0.10),
    "thoughtful": (0.91, 0.71, 0.22),
}
AUDIO_LIMIT = 12 * 1024 * 1024


class SpeechError(Exception):
    pass


class Voice:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.asr = None
        self.tts = None
        self.style = None
        self.asr_lock = Lock()
        self.tts_lock = Lock()

    def load_asr(self) -> None:
        from faster_whisper import WhisperModel

        if self.asr is None:
            self.asr = WhisperModel(
                "base", device="cpu", compute_type="int8",
                download_root=str(self.settings.voice_model_dir / "whisper"), cpu_threads=4,
            )

    def load_tts(self) -> None:
        from huggingface_hub import snapshot_download
        from supertonic import TTS

        if self.tts is None:
            directory = self.settings.voice_model_dir / "supertonic"
            files = (
                "config.json", f"voice_styles/{VOICE_PRESET}.json", "onnx/tts.json",
                "onnx/unicode_indexer.json", "onnx/duration_predictor.onnx",
                "onnx/text_encoder.onnx", "onnx/vector_estimator.onnx", "onnx/vocoder.onnx",
            )
            if not all((directory / filename).is_file() for filename in files):
                snapshot_download(
                    TTS_REPO, revision=TTS_REVISION, local_dir=directory, allow_patterns=files,
                )
            tts = TTS(model="supertonic-3", model_dir=directory, auto_download=False)
            self.style = tts.get_voice_style(voice_name=VOICE_PRESET)
            self.tts = tts

    def prepare(self) -> None:
        with self.asr_lock:
            self.load_asr()
        with self.tts_lock:
            self.load_tts()

    def transcribe(self, audio: bytes) -> str:
        try:
            with self.asr_lock:
                self.load_asr()
                segments, _ = self.asr.transcribe(
                    io.BytesIO(audio), language="ru", beam_size=1, vad_filter=True,
                    condition_on_previous_text=False,
                )
                text = " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as exc:
            raise SpeechError("Не удалось распознать аудио. Проверь микрофон и установку голосовых моделей.") from exc
        if not text:
            raise SpeechError("Речь не распознана. Попробуй сказать чуть громче.")
        return text[:2400]

    def speak(self, text: str, emotion: Emotion) -> bytes:
        try:
            import numpy as np
            import soundfile as sf

            speed, peak, pause = DELIVERY[emotion]
            with self.tts_lock:
                self.load_tts()
                waveform, duration = self.tts.synthesize(text, voice_style=self.style, lang="ru", speed=speed)
                rate = self.tts.sample_rate
            audio = waveform[0, :int(duration[0] * rate)]
            audio_peak = float(np.max(np.abs(audio)))
            if audio_peak > 0.001:
                audio = audio * (peak / audio_peak)
            out = io.BytesIO()
            sf.write(out, np.pad(audio, (0, int(rate * pause))), rate, format="WAV", subtype="PCM_16")
            return out.getvalue()
        except Exception as exc:
            raise SpeechError("Голос сейчас недоступен. Проверь установку голосовых моделей и повтори.") from exc


if __name__ == "__main__":
    Voice(Settings()).prepare()
    print("Голосовые модели готовы.")

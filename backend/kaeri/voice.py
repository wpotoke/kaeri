import io
import logging
import os
from threading import Lock

import httpx

from .config import Settings
from .domain import Emotion

TTS_REPO = "supertone-oss-archive/supertonic-3"
TTS_REVISION = "aafc6e32416a594460b32413efc49d7fe4ce6d46"
VOICE_PRESET = "F3"
STUDIO_SPEED: dict[Emotion, float] = {
    "calm": 1.0, "concern": 0.94, "warm": 0.97, "joy": 1.06, "thoughtful": 0.96, "upset": 0.91,
}
DELIVERY: dict[Emotion, tuple[float, float]] = {
    "calm": (1.00, 0.79), "concern": (0.87, 0.67), "warm": (0.94, 0.76),
    "joy": (1.10, 0.86), "thoughtful": (0.91, 0.71), "upset": (0.88, 0.64),
}
AUDIO_LIMIT = 12 * 1024 * 1024
logger = logging.getLogger(__name__)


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

    def load_asr(self, local_files_only: bool = False) -> None:
        from faster_whisper import WhisperModel

        if self.asr is None:
            self.asr = WhisperModel(
                "base", device="cpu", compute_type="int8",
                download_root=str(self.settings.voice_model_dir / "whisper"), cpu_threads=min(4, os.cpu_count() or 1),
                local_files_only=local_files_only,
            )

    def warm_asr(self) -> None:
        if not (self.settings.voice_model_dir / "whisper").is_dir():
            return
        try:
            with self.asr_lock:
                self.load_asr(local_files_only=True)
        except Exception as exc:
            logger.warning("Cached Whisper model could not warm up (%s)", type(exc).__name__)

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
        if self.settings.voice_tts_provider == "voicestudio":
            url = str(self.settings.voicestudio_url).rstrip("/")
            try:
                httpx.get(f"{url}/health", timeout=5, trust_env=False).raise_for_status()
            except httpx.HTTPError as exc:
                raise SpeechError("Запусти локальный сервер VoiceStudio для озвучки.") from exc
        else:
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
        if self.settings.voice_tts_provider == "voicestudio":
            return self.speak_with_studio(text, emotion)
        try:
            import numpy as np
            import soundfile as sf

            speed, peak = DELIVERY[emotion]
            with self.tts_lock:
                self.load_tts()
                waveform, duration = self.tts.synthesize(text, voice_style=self.style, lang="ru", speed=speed)
                rate = self.tts.sample_rate
            audio = waveform[0, :int(duration[0] * rate)]
            audio_peak = float(np.max(np.abs(audio)))
            if audio_peak > 0.001:
                audio = audio * (peak / audio_peak)
            out = io.BytesIO()
            sf.write(out, audio, rate, format="WAV", subtype="PCM_16")
            return out.getvalue()
        except Exception as exc:
            raise SpeechError("Голос сейчас недоступен. Проверь установку голосовых моделей и повтори.") from exc

    def speak_with_studio(self, text: str, emotion: Emotion) -> bytes:
        settings = self.settings
        payload = {
            "model": settings.voicestudio_tts_model,
            "voice": settings.voicestudio_voice,
            "input": text,
            "language": "ru",
            "response_format": "wav",
            "speed": STUDIO_SPEED[emotion],
        }
        if settings.voicestudio_voice == "default" and settings.voicestudio_tts_model in ("omnivoice", "omnivoice-gguf"):
            payload.update(instruct="female, young adult", seed=4321)
        if settings.voicestudio_num_steps is not None:
            payload["num_step"] = settings.voicestudio_num_steps
        key = settings.voicestudio_api_key.get_secret_value().strip()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        url = str(settings.voicestudio_url).rstrip("/")
        try:
            with self.tts_lock:
                response = httpx.post(
                    f"{url}/v1/audio/speech", json=payload, headers=headers,
                    timeout=httpx.Timeout(90, connect=3), trust_env=False,
                )
                response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise SpeechError("VoiceStudio долго синтезирует речь. Попробуй короткую фразу.") from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                message = "VoiceStudio отклонил запрос. Проверь условия модели и доступ к API."
            elif exc.response.status_code in (400, 404, 422):
                message = "Проверь, что выбранная модель и голос доступны в VoiceStudio."
            elif exc.response.status_code in (429, 503):
                message = "VoiceStudio занят или ещё загружает модель. Попробуй ещё раз."
            else:
                message = "VoiceStudio не смог синтезировать эту реплику."
            raise SpeechError(message) from exc
        except httpx.RequestError as exc:
            raise SpeechError("VoiceStudio недоступен. Проверь, запущен ли локальный сервер.") from exc
        clip = response.content
        if len(clip) < 44 or clip[:4] != b"RIFF" or clip[8:12] != b"WAVE":
            raise SpeechError("VoiceStudio вернул некорректный аудиофайл.")
        return clip


if __name__ == "__main__":
    Voice(Settings()).prepare()
    print("Голосовые модели готовы.")

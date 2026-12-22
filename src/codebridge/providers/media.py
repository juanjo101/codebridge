"""
Isolated multimedia provider for NVIDIA Cosmos3 Nano, Nemotron Omni QA, and Magpie TTS.

Official Cosmos3 Nano endpoint:
  POST https://ai.api.nvidia.com/v1/cosmos/nvidia/cosmos3-nano
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx

from codebridge.config import PROJECT_ROOT, get_settings

logger = logging.getLogger(__name__)

COSMOS3_NANO_URL = "https://ai.api.nvidia.com/v1/cosmos/nvidia/cosmos3-nano"
MAGPIE_TTS_URL = "https://ai.api.nvidia.com/v1/audio/nvidia/magpie-tts-multilingual"

VALID_RESOLUTIONS = {
    "256_16_9": (448, 256),
    "256_1_1": (256, 256),
    "256_9_16": (256, 448),
    "480_16_9": (832, 480),
    "480_1_1": (480, 480),
    "480_9_16": (480, 832),
    "480_4_3": (640, 480),
    "480_3_4": (480, 640),
    "720_16_9": (1280, 720),
    "720_1_1": (720, 720),
    "720_9_16": (720, 1280),
}

ModelMode = Literal["text2video", "image2video", "video2video"]


class MediaProviderError(Exception):
    """Normalized error from multimedia providers."""

    def __init__(self, status_code: int, code: str, message: str, uncertain: bool = False):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.uncertain = uncertain
        super().__init__(f"[{status_code} {code}] {message}")


@dataclass
class MediaJob:
    """Persistent state for a multimedia generation job."""

    job_id: str
    request_hash: str
    mode: str
    status: Literal["pending", "running", "completed", "failed", "uncertain", "cancelled"]
    created_at: float
    updated_at: float
    output_path: str | None = None
    metadata_path: str | None = None
    error: str | None = None
    params: dict[str, Any] = field(default_factory=dict)


class CosmosMediaProvider:
    """Isolated provider for NVIDIA Cosmos3 Nano video generation and media services."""

    def __init__(self, output_dir: Path | None = None) -> None:
        self.output_dir = output_dir or (PROJECT_ROOT / "outputs" / "media")
        self.jobs_dir = self.output_dir / "jobs"
        self.cache_dir = self.output_dir / "cache"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._cancel_events: dict[str, asyncio.Event] = {}

    def _headers(self) -> dict[str, str]:
        settings = get_settings()
        if not settings.nvidia_api_key_configured:
            raise MediaProviderError(
                401,
                "NVIDIA_API_KEY_MISSING",
                "NVIDIA_API_KEY no está configurada en el entorno o .env.",
            )
        return {
            "Authorization": f"Bearer {settings.nvidia_api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @staticmethod
    def compute_request_hash(payload: dict[str, Any]) -> str:
        """Deterministic hash for caching and deduplication."""
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

    def _save_job(self, job: MediaJob) -> None:
        job.updated_at = time.time()
        path = self.jobs_dir / f"{job.job_id}.json"
        path.write_text(json.dumps(asdict(job), indent=2, ensure_ascii=False), encoding="utf-8")

    def get_job(self, job_id: str) -> MediaJob | None:
        path = self.jobs_dir / f"{job_id}.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return MediaJob(**data)

    def cancel_job(self, job_id: str) -> MediaJob | None:
        """Signal local cancellation for a running/pending job."""
        ev = self._cancel_events.get(job_id)
        if ev is not None:
            ev.set()
        job = self.get_job(job_id)
        if job and job.status in ("pending", "running", "uncertain"):
            job.status = "cancelled"
            job.error = "Cancelado localmente por el usuario."
            self._save_job(job)
        return job

    @staticmethod
    def validate_video_params(
        mode: ModelMode,
        prompt: str,
        resolution: str,
        num_frames: int,
        fps: int,
        num_inference_steps: int,
    ) -> None:
        if not prompt or not prompt.strip():
            raise MediaProviderError(422, "INVALID_PROMPT", "El prompt no puede estar vacío.")
        if resolution not in VALID_RESOLUTIONS:
            raise MediaProviderError(
                422,
                "INVALID_RESOLUTION",
                f"Resolución '{resolution}' no soportada. Válidas: {sorted(VALID_RESOLUTIONS)}",
            )
        if not (1 <= num_frames <= 297):
            raise MediaProviderError(
                422, "INVALID_NUM_FRAMES", "num_frames debe estar entre 1 y 297."
            )
        if not (1 <= fps <= 60):
            raise MediaProviderError(422, "INVALID_FPS", "fps debe estar entre 1 y 60.")
        if not (1 <= num_inference_steps <= 100):
            raise MediaProviderError(
                422, "INVALID_STEPS", "num_inference_steps debe estar entre 1 y 100."
            )
        if mode not in ("text2video", "image2video", "video2video"):
            raise MediaProviderError(422, "INVALID_MODE", f"Modo '{mode}' no soportado.")

    async def generate_video(
        self,
        *,
        mode: ModelMode = "text2video",
        prompt: str,
        resolution: str = "480_16_9",
        num_frames: int = 25,
        fps: int = 24,
        num_inference_steps: int = 35,
        guidance_scale: float = 6.0,
        flow_shift: float = 10.0,
        image_b64: str | None = None,
        video_b64: str | None = None,
        use_cache: bool = True,
        timeout: float = 300.0,
    ) -> MediaJob:
        """Generate video via NVIDIA Cosmos3 Nano, saving decoded MP4 and metadata."""
        self.validate_video_params(
            mode, prompt, resolution, num_frames, fps, num_inference_steps
        )

        payload: dict[str, Any] = {
            "model_mode": mode,
            "prompt": prompt.strip(),
            "num_inference_steps": num_inference_steps,
            "guidance_scale": guidance_scale,
            "flow_shift": flow_shift,
            "fps": fps,
            "resolution": resolution,
            "num_frames": num_frames,
        }
        if mode == "image2video":
            if not image_b64:
                raise MediaProviderError(
                    422, "MISSING_IMAGE", "image2video requiere image_b64."
                )
            payload["image"] = image_b64
        elif mode == "video2video":
            if not video_b64:
                raise MediaProviderError(
                    422, "MISSING_VIDEO", "video2video requiere video_b64."
                )
            payload["video"] = video_b64

        req_hash = self.compute_request_hash(payload)
        cache_meta = self.cache_dir / f"{req_hash}.json"
        if use_cache and cache_meta.exists():
            cached = json.loads(cache_meta.read_text(encoding="utf-8"))
            if Path(cached["output_path"]).exists():
                logger.info("Cosmos3 Nano cache hit hash=%s", req_hash)
                return MediaJob(
                    job_id=f"cache-{req_hash[:12]}",
                    request_hash=req_hash,
                    mode=mode,
                    status="completed",
                    created_at=cached.get("created_at", time.time()),
                    updated_at=time.time(),
                    output_path=cached["output_path"],
                    metadata_path=str(cache_meta),
                    params={
                        "resolution": resolution,
                        "native_pixels": VALID_RESOLUTIONS[resolution],
                        "num_frames": num_frames,
                        "fps": fps,
                        "num_inference_steps": num_inference_steps,
                        "cached": True,
                    },
                )

        job_id = f"cosmos-{uuid.uuid4().hex[:12]}"
        cancel_event = asyncio.Event()
        self._cancel_events[job_id] = cancel_event

        job = MediaJob(
            job_id=job_id,
            request_hash=req_hash,
            mode=mode,
            status="running",
            created_at=time.time(),
            updated_at=time.time(),
            params={
                "resolution": resolution,
                "native_pixels": VALID_RESOLUTIONS[resolution],
                "num_frames": num_frames,
                "fps": fps,
                "num_inference_steps": num_inference_steps,
            },
        )
        self._save_job(job)

        try:
            headers = self._headers()
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=15.0)) as client:
                req_task = asyncio.create_task(
                    client.post(COSMOS3_NANO_URL, headers=headers, json=payload)
                )
                cancel_task = asyncio.create_task(cancel_event.wait())
                done, pending = await asyncio.wait(
                    {req_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()

                if cancel_event.is_set():
                    job.status = "cancelled"
                    job.error = "Cancelado localmente antes de completar."
                    self._save_job(job)
                    return job

                resp = req_task.result()

            if resp.status_code in (401, 403, 422, 429):
                err_map = {
                    401: ("UNAUTHORIZED", "NVIDIA_API_KEY inválida o expirada."),
                    403: ("FORBIDDEN", "Cuenta sin acceso o cuota agotada para Cosmos3 Nano."),
                    422: ("VALIDATION_ERROR", f"Parámetros rechazados por NVIDIA: {resp.text[:300]}"),
                    429: ("RATE_LIMITED", "Límite de tasa/cuota alcanzado en NVIDIA NIM."),
                }
                code, msg = err_map[resp.status_code]
                job.status = "failed"
                job.error = msg
                self._save_job(job)
                raise MediaProviderError(resp.status_code, code, msg)

            if resp.status_code >= 400:
                job.status = "failed"
                job.error = f"HTTP {resp.status_code}: {resp.text[:300]}"
                self._save_job(job)
                raise MediaProviderError(resp.status_code, "NVIDIA_HTTP_ERROR", job.error)

            data = resp.json()
            b64_video = data.get("b64_video")
            if not b64_video:
                job.status = "uncertain"
                job.error = "Respuesta sin b64_video; no se duplica solicitud automáticamente."
                self._save_job(job)
                raise MediaProviderError(502, "MISSING_B64_VIDEO", job.error, uncertain=True)

            video_bytes = base64.b64decode(b64_video, validate=True)
            mp4_path = self.output_dir / f"{job_id}.mp4"
            mp4_path.write_bytes(video_bytes)

            meta = {
                "job_id": job_id,
                "request_hash": req_hash,
                "provider": "nvidia/cosmos3-nano",
                "mode": mode,
                "resolution": resolution,
                "native_pixels": VALID_RESOLUTIONS[resolution],
                "num_frames": num_frames,
                "fps": fps,
                "num_inference_steps": num_inference_steps,
                "output_path": str(mp4_path),
                "bytes": len(video_bytes),
                "created_at": job.created_at,
            }
            meta_path = self.output_dir / f"{job_id}.meta.json"
            meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
            cache_meta.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

            job.status = "completed"
            job.output_path = str(mp4_path)
            job.metadata_path = str(meta_path)
            self._save_job(job)
            return job

        except httpx.TimeoutException as exc:
            job.status = "uncertain"
            job.error = f"Timeout esperando Cosmos3 Nano ({exc}); resultado incierto, no se reintenta automáticamente."
            self._save_job(job)
            raise MediaProviderError(504, "TIMEOUT_UNCERTAIN", job.error, uncertain=True) from exc
        except MediaProviderError:
            raise
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
            self._save_job(job)
            raise MediaProviderError(500, "MEDIA_INTERNAL_ERROR", str(exc)) from exc
        finally:
            self._cancel_events.pop(job_id, None)

    async def qa_visual(self, image_b64: str, prompt: str) -> dict[str, Any]:
        """Visual QA using Nemotron / VLM via NVIDIA Chat Completions."""
        settings = get_settings()
        headers = self._headers()
        model = settings.nvidia_default_model or "nvidia/llama-3.1-nemotron-nano-vl-8b-v1"
        payload = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                        },
                    ],
                }
            ],
            "max_tokens": 512,
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{settings.nvidia_base_url_clean}/chat/completions",
                headers=headers,
                json=payload,
            )
        if resp.status_code >= 400:
            raise MediaProviderError(
                resp.status_code, "QA_ERROR", f"Error QA visual: {resp.text[:250]}"
            )
        return resp.json()

    async def generate_voice_es(
        self, text: str, voice: str = "es-ES-Female", output_name: str | None = None
    ) -> dict[str, Any]:
        """Spanish TTS via NVIDIA Magpie (only if enabled on free account)."""
        headers = self._headers()
        payload = {"text": text, "language": "es-ES", "voice": voice}
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(MAGPIE_TTS_URL, headers=headers, json=payload)
        if resp.status_code in (401, 403, 404, 429):
            raise MediaProviderError(
                resp.status_code,
                "MAGPIE_UNAVAILABLE",
                f"Magpie TTS no disponible/habilitado para esta cuenta (HTTP {resp.status_code}).",
            )
        if resp.status_code >= 400:
            raise MediaProviderError(
                resp.status_code, "MAGPIE_ERROR", f"Error Magpie TTS: {resp.text[:250]}"
            )
        out_path = self.output_dir / f"{output_name or uuid.uuid4().hex[:10]}.wav"
        out_path.write_bytes(resp.content)
        return {"output_path": str(out_path), "bytes": len(resp.content), "voice": voice}


_media_provider: CosmosMediaProvider | None = None


def get_media_provider() -> CosmosMediaProvider:
    global _media_provider
    if _media_provider is None:
        _media_provider = CosmosMediaProvider()
    return _media_provider


def reset_media_provider() -> None:
    global _media_provider
    _media_provider = None

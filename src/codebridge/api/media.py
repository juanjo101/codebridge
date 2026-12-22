"""
Authenticated multimedia API routes for CodeBridge Media.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from codebridge.media.editor import LocalEditorError, probe_video, render_video
from codebridge.providers.media import MediaProviderError, get_media_provider
from codebridge.security.auth import validate_local_token

logger = logging.getLogger(__name__)
router = APIRouter()


class VideoGenerationRequest(BaseModel):
    mode: Literal["text2video", "image2video", "video2video"] = "text2video"
    prompt: str = Field(..., min_length=1)
    resolution: str = "480_16_9"
    num_frames: int = Field(default=25, ge=1, le=297)
    fps: int = Field(default=24, ge=1, le=60)
    num_inference_steps: int = Field(default=35, ge=1, le=100)
    guidance_scale: float = 6.0
    flow_shift: float = 10.0
    image_b64: str | None = None
    video_b64: str | None = None
    use_cache: bool = True


class VoiceRequest(BaseModel):
    text: str = Field(..., min_length=1)
    voice: str = "es-ES-Female"
    output_name: str | None = None


class QARequest(BaseModel):
    image_b64: str = Field(..., min_length=1)
    prompt: str = "Evalúa continuidad visual, artefactos y calidad de esta toma."


class RenderRequest(BaseModel):
    inputs: list[str]
    output_path: str
    orientation: Literal["horizontal", "vertical"] = "horizontal"
    quality: Literal["native", "1080p", "4k"] = "1080p"
    title_text: str | None = None
    audio_path: str | None = None
    native_resolution: str = "480_16_9"


@router.post("/v1/media/video", dependencies=[Depends(validate_local_token)])
async def create_video(req: VideoGenerationRequest) -> Any:
    try:
        provider = get_media_provider()
        job = await provider.generate_video(
            mode=req.mode,
            prompt=req.prompt,
            resolution=req.resolution,
            num_frames=req.num_frames,
            fps=req.fps,
            num_inference_steps=req.num_inference_steps,
            guidance_scale=req.guidance_scale,
            flow_shift=req.flow_shift,
            image_b64=req.image_b64,
            video_b64=req.video_b64,
            use_cache=req.use_cache,
        )
        return JSONResponse(content=asdict(job))
    except MediaProviderError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "uncertain": exc.uncertain}},
        )


@router.get("/v1/media/jobs/{job_id}", dependencies=[Depends(validate_local_token)])
async def get_media_job(job_id: str) -> Any:
    job = get_media_provider().get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": {"code": "JOB_NOT_FOUND", "message": job_id}})
    return JSONResponse(content=asdict(job))


@router.post("/v1/media/jobs/{job_id}/cancel", dependencies=[Depends(validate_local_token)])
async def cancel_media_job(job_id: str) -> Any:
    job = get_media_provider().cancel_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": {"code": "JOB_NOT_FOUND", "message": job_id}})
    return JSONResponse(content=asdict(job))


@router.post("/v1/media/voice", dependencies=[Depends(validate_local_token)])
async def create_voice(req: VoiceRequest) -> Any:
    try:
        res = await get_media_provider().generate_voice_es(
            text=req.text, voice=req.voice, output_name=req.output_name
        )
        return JSONResponse(content=res)
    except MediaProviderError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )


@router.post("/v1/media/qa", dependencies=[Depends(validate_local_token)])
async def visual_qa(req: QARequest) -> Any:
    try:
        res = await get_media_provider().qa_visual(image_b64=req.image_b64, prompt=req.prompt)
        return JSONResponse(content=res)
    except MediaProviderError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )


@router.post("/v1/media/render", dependencies=[Depends(validate_local_token)])
async def render_media(req: RenderRequest) -> Any:
    try:
        res = render_video(
            inputs=[Path(p) for p in req.inputs],
            output_path=Path(req.output_path),
            orientation=req.orientation,
            quality=req.quality,
            title_text=req.title_text,
            audio_path=Path(req.audio_path) if req.audio_path else None,
            native_resolution=req.native_resolution,
        )
        return JSONResponse(content=res)
    except LocalEditorError as exc:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "LOCAL_EDITOR_ERROR", "message": str(exc)}},
        )

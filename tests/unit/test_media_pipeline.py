"""Unit and mocked integration tests for CodeBridge Media."""

from __future__ import annotations

import base64
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from codebridge.api.app import create_app
from codebridge.config import get_settings, reset_settings
from codebridge.media.editor import EXPORT_DIMENSIONS, generate_motion_canvas_scene
from codebridge.media.series import (
    CharacterProfile,
    EpisodeStoryboard,
    SceneSpec,
    SeriesBible,
    SeriesProductionManager,
)
from codebridge.providers.media import (
    COSMOS3_NANO_URL,
    CosmosMediaProvider,
    MediaProviderError,
)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cosmos_video_generation_and_cache(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-key")
    reset_settings()
    provider = CosmosMediaProvider(output_dir=tmp_path)
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    b64_mp4 = base64.b64encode(fake_mp4).decode("ascii")

    with respx.mock:
        route = respx.post(COSMOS3_NANO_URL).mock(
            return_value=httpx.Response(200, json={"b64_video": b64_mp4})
        )
        job = await provider.generate_video(
            mode="text2video",
            prompt="Un robot saluda en un taller",
            resolution="480_16_9",
            num_frames=25,
            fps=24,
            num_inference_steps=35,
        )
        assert job.status == "completed"
        assert job.output_path is not None
        assert Path(job.output_path).read_bytes() == fake_mp4
        assert route.call_count == 1

        # Second call with same params hits cache without duplicating request
        job_cached = await provider.generate_video(
            mode="text2video",
            prompt="Un robot saluda en un taller",
            resolution="480_16_9",
            num_frames=25,
            fps=24,
            num_inference_steps=35,
        )
        assert job_cached.params.get("cached") is True
        assert route.call_count == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cosmos_error_429_and_validation(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-key")
    reset_settings()
    provider = CosmosMediaProvider(output_dir=tmp_path)

    with pytest.raises(MediaProviderError) as exc_val:
        await provider.generate_video(
            mode="text2video", prompt="test", resolution="invalid_res"
        )
    assert exc_val.value.status_code == 422

    with respx.mock:
        respx.post(COSMOS3_NANO_URL).mock(
            return_value=httpx.Response(429, json={"detail": "rate limit"})
        )
        with pytest.raises(MediaProviderError) as exc_rate:
            await provider.generate_video(mode="text2video", prompt="test rate limit")
        assert exc_rate.value.status_code == 429


@pytest.mark.unit
def test_series_selective_scene_update(tmp_path: Path):
    mgr = SeriesProductionManager(base_dir=tmp_path)
    bible = SeriesBible(
        series_id="demo-serie",
        title="Aventuras en CodeBridge",
        style="2D",
        locations={"taller": "Taller futurista con monitores"},
        characters={
            "nico": CharacterProfile(
                name="Nico", description="Robot pequeño azul", wardrobe="Chaleco amarillo"
            )
        },
    )
    mgr.save_bible(bible)
    sb = EpisodeStoryboard(
        episode_id="ep01",
        series_id="demo-serie",
        title="El primer arranque",
        scenes=[
            SceneSpec("s1", 1, "taller", ["nico"], "Nico enciende la consola"),
            SceneSpec("s2", 2, "taller", ["nico"], "Nico celebra el éxito"),
        ],
    )
    mgr.save_storyboard(sb)
    prompt = mgr.build_scene_prompt(bible, sb.scenes[0])
    assert "2D" in prompt and "Nico" in prompt

    updated = mgr.update_scene_take(
        "demo-serie", "ep01", "s1", take_video_path="/tmp/s1.mp4", approved=True
    )
    assert updated.scenes[0].approved is True
    assert updated.scenes[1].approved is False


@pytest.mark.unit
def test_motion_canvas_and_export_dimensions(tmp_path: Path):
    scene = generate_motion_canvas_scene(tmp_path, "intro", "CodeBridge Media", "Demo")
    assert scene.exists()
    assert EXPORT_DIMENSIONS[("horizontal", "1080p")] == (1920, 1080)
    assert EXPORT_DIMENSIONS[("vertical", "4k")] == (2160, 3840)


@pytest.mark.integration
def test_media_and_mcp_require_auth():
    reset_settings()
    app = create_app()
    client = TestClient(app)
    r_media = client.post("/v1/media/video", json={"prompt": "hola"})
    assert r_media.status_code == 401
    r_mcp = client.post("/mcp/messages", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r_mcp.status_code == 401

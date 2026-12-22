"""
Official MCP SDK server for CodeBridge Media (stdio & Streamable HTTP compatible).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from codebridge.media.editor import generate_motion_canvas_scene, probe_video, render_video
from codebridge.media.series import SeriesBible, SeriesProductionManager
from codebridge.providers.media import get_media_provider

mcp = FastMCP("codebridge-media")


@mcp.tool()
async def cbm_video(
    prompt: str,
    mode: str = "text2video",
    resolution: str = "480_16_9",
    num_frames: int = 25,
    fps: int = 24,
    num_inference_steps: int = 35,
) -> str:
    """Genera un video con NVIDIA Cosmos3 Nano y devuelve la ruta al MP4 y metadatos."""
    job = await get_media_provider().generate_video(
        mode=mode,  # type: ignore[arg-type]
        prompt=prompt,
        resolution=resolution,
        num_frames=num_frames,
        fps=fps,
        num_inference_steps=num_inference_steps,
    )
    return json.dumps(asdict(job), indent=2, ensure_ascii=False)


@mcp.tool()
def cbm_motion(project_dir: str, scene_name: str, title: str, subtitle: str = "") -> str:
    """Genera una escena TypeScript de Motion Canvas para motion graphics en CPU."""
    path = generate_motion_canvas_scene(Path(project_dir), scene_name, title, subtitle)
    return str(path)


@mcp.tool()
def cbm_render(
    inputs: list[str],
    output_path: str,
    orientation: str = "horizontal",
    quality: str = "1080p",
    title_text: str | None = None,
) -> str:
    """Ensambla y exporta video con FFmpeg distinguiendo resolución nativa y escalada."""
    res = render_video(
        inputs=[Path(p) for p in inputs],
        output_path=Path(output_path),
        orientation=orientation,  # type: ignore[arg-type]
        quality=quality,  # type: ignore[arg-type]
        title_text=title_text,
    )
    return json.dumps(res, indent=2, ensure_ascii=False)


@mcp.tool()
def cbm_series_create(series_id: str, title: str, style: str = "2D") -> str:
    """Crea o actualiza la biblia de una serie animada."""
    mgr = SeriesProductionManager()
    bible = SeriesBible(series_id=series_id, title=title, style=style)  # type: ignore[arg-type]
    path = mgr.save_bible(bible)
    return str(path)


@mcp.tool()
def cbm_audit(video_path: str) -> str:
    """Audita un archivo de video local usando ffprobe."""
    info = probe_video(Path(video_path))
    return json.dumps(info, indent=2, ensure_ascii=False)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

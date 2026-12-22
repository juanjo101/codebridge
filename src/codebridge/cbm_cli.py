"""
CLI unificada para CodeBridge Media (`cbm`).

Subcomandos:
  image, video, animate, motion, voice, storyboard, series, episode, enhance, render, audit
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
from dataclasses import asdict
from pathlib import Path

from codebridge.media.editor import generate_motion_canvas_scene, probe_video, render_video
from codebridge.media.series import (
    EpisodeStoryboard,
    SceneSpec,
    SeriesBible,
    SeriesProductionManager,
)
from codebridge.providers.media import get_media_provider
from codebridge.providers.nvidia import get_provider


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cbm", description="CodeBridge Media CLI")
    sub = p.add_subparsers(dest="command", required=True)

    # image
    p_img = sub.add_parser("image", help="Genera imagen de referencia con FLUX")
    p_img.add_argument("prompt")
    p_img.add_argument("--size", default="1024x1024")

    # video
    p_vid = sub.add_parser("video", help="Genera video texto-a-video con Cosmos3 Nano")
    p_vid.add_argument("prompt")
    p_vid.add_argument("--resolution", default="480_16_9")
    p_vid.add_argument("--frames", type=int, default=25)
    p_vid.add_argument("--fps", type=int, default=24)
    p_vid.add_argument("--steps", type=int, default=35)

    # animate (image2video)
    p_anim = sub.add_parser("animate", help="Anima una imagen (image2video)")
    p_anim.add_argument("image_path")
    p_anim.add_argument("prompt")
    p_anim.add_argument("--resolution", default="480_16_9")
    p_anim.add_argument("--frames", type=int, default=25)

    # motion (Motion Canvas)
    p_mot = sub.add_parser("motion", help="Crea escena Motion Canvas")
    p_mot.add_argument("project_dir")
    p_mot.add_argument("scene_name")
    p_mot.add_argument("title")
    p_mot.add_argument("--subtitle", default="")

    # voice (Magpie)
    p_voi = sub.add_parser("voice", help="Genera voz en español (Magpie si disponible)")
    p_voi.add_argument("text")
    p_voi.add_argument("--voice", default="es-ES-Female")

    # series
    p_ser = sub.add_parser("series", help="Crea biblia de serie animada")
    p_ser.add_argument("series_id")
    p_ser.add_argument("title")
    p_ser.add_argument("--style", default="2D", choices=["2D", "3D", "anime"])

    # storyboard
    p_sb = sub.add_parser("storyboard", help="Crea storyboard de episodio")
    p_sb.add_argument("series_id")
    p_sb.add_argument("episode_id")
    p_sb.add_argument("title")

    # episode
    p_ep = sub.add_parser("episode", help="Inspecciona un episodio")
    p_ep.add_argument("series_id")
    p_ep.add_argument("episode_id")

    # enhance (video2video)
    p_enh = sub.add_parser("enhance", help="Mejora/transforma video (video2video)")
    p_enh.add_argument("video_path")
    p_enh.add_argument("prompt")

    # render (FFmpeg)
    p_ren = sub.add_parser("render", help="Renderiza y exporta con FFmpeg")
    p_ren.add_argument("output_path")
    p_ren.add_argument("inputs", nargs="+")
    p_ren.add_argument("--orientation", default="horizontal", choices=["horizontal", "vertical"])
    p_ren.add_argument("--quality", default="1080p", choices=["native", "1080p", "4k"])
    p_ren.add_argument("--title", default=None)

    # audit (ffprobe)
    p_aud = sub.add_parser("audit", help="Audita archivo multimedia con ffprobe")
    p_aud.add_argument("video_path")

    return p


async def _run_async(args: argparse.Namespace) -> int:
    media = get_media_provider()
    if args.command == "image":
        res = await get_provider().generate_image(prompt=args.prompt, size=args.size)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if args.command == "video":
        job = await media.generate_video(
            mode="text2video",
            prompt=args.prompt,
            resolution=args.resolution,
            num_frames=args.frames,
            fps=args.fps,
            num_inference_steps=args.steps,
        )
        print(json.dumps(asdict(job), indent=2, ensure_ascii=False))
        return 0
    if args.command == "animate":
        img_b64 = base64.b64encode(Path(args.image_path).read_bytes()).decode("ascii")
        job = await media.generate_video(
            mode="image2video",
            prompt=args.prompt,
            resolution=args.resolution,
            num_frames=args.frames,
            image_b64=img_b64,
        )
        print(json.dumps(asdict(job), indent=2, ensure_ascii=False))
        return 0
    if args.command == "enhance":
        vid_b64 = base64.b64encode(Path(args.video_path).read_bytes()).decode("ascii")
        job = await media.generate_video(
            mode="video2video", prompt=args.prompt, video_b64=vid_b64
        )
        print(json.dumps(asdict(job), indent=2, ensure_ascii=False))
        return 0
    if args.command == "voice":
        res = await media.generate_voice_es(text=args.text, voice=args.voice)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if args.command == "motion":
        path = generate_motion_canvas_scene(
            Path(args.project_dir), args.scene_name, args.title, args.subtitle
        )
        print(str(path))
        return 0
    if args.command == "series":
        mgr = SeriesProductionManager()
        path = mgr.save_bible(SeriesBible(series_id=args.series_id, title=args.title, style=args.style))
        print(str(path))
        return 0
    if args.command == "storyboard":
        mgr = SeriesProductionManager()
        sb = EpisodeStoryboard(
            episode_id=args.episode_id,
            series_id=args.series_id,
            title=args.title,
            scenes=[
                SceneSpec(
                    scene_id="scene-01",
                    order=1,
                    location="escenario-principal",
                    characters=["protagonista"],
                    action_prompt="Escena inicial de presentación",
                )
            ],
        )
        print(str(mgr.save_storyboard(sb)))
        return 0
    if args.command == "episode":
        mgr = SeriesProductionManager()
        sb = mgr.load_storyboard(args.series_id, args.episode_id)
        print(json.dumps(asdict(sb) if sb else {"error": "not_found"}, indent=2, ensure_ascii=False))
        return 0
    if args.command == "render":
        res = render_video(
            inputs=[Path(p) for p in args.inputs],
            output_path=Path(args.output_path),
            orientation=args.orientation,
            quality=args.quality,
            title_text=args.title,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if args.command == "audit":
        print(json.dumps(probe_video(Path(args.video_path)), indent=2, ensure_ascii=False))
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_async(args))


if __name__ == "__main__":
    sys.exit(main())

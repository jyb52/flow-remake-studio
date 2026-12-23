#!/usr/bin/env python3
"""
Autonomous Closed-Loop Self-Evaluation & Optimization Runner for Local Windows / macOS PC.

Designed for running inside Antigravity Desktop (local workspace mode) alongside your logged-in
Google Flow browser (`launch_chrome_for_flow.bat`):

  1. Reads real source video + model + garment + background from a local folder (e.g. `F:\\AI视频素材`).
  2. Executes Step 1 (cut/camera/transition + exact-integer silent `flow_input.mp4`).
  3. Optionally runs Step 1B (Gemini 3.5 Flash VLM shot choreography enrichment if GEMINI_API_KEY is set).
  4. Executes Step 2 (Nano Banana keyframe edit via `hualun-flow` in your local Chrome/Edge).
  5. Executes Step 3 (Omni 1.2 Flash 1:1 video edit via `hualun-flow`, 360p cheap draft by default!).
  6. Executes Step 4 (Optical-Flow QA + timing_offset_ms + VLM 3-frame QA + DTW & camera-trajectory lock).
  7. Renders a 6-panel Left-vs-Right contact sheet (`eval_sbs_contact_sheet.jpg`) and `eval_report.json`
     so a local AI Agent can visually inspect real Flow outputs, diagnose flaws, edit code, and re-run!

Example usage on Windows:
    .venv\\Scripts\\python.exe scripts\\auto_flow_eval.py ^
        --video "F:\\AI视频素材\\source.mp4" ^
        --model "F:\\AI视频素材\\model.jpg" ^
        --garment "F:\\AI视频素材\\garment.jpg" ^
        --background "F:\\AI视频素材\\bg.jpg" ^
        --resolution 360 --max-video-credits 50 --max-shots 2
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.models import RenderSettings  # noqa: E402
from app.pipeline.gemini_engine import enrich_shot_prompts_with_vlm, get_api_key, run_gemini_vlm_qa  # noqa: E402
from app.pipeline.hualun_flow_engine import (  # noqa: E402
    edit_keyframe_via_hualun,
    generate_shot_video_via_hualun,
    get_hualun_status,
)
from app.pipeline.step1_analyzer import analyze_video_step1, probe_video  # noqa: E402
from app.pipeline.step2_prompts import generate_all_prompts  # noqa: E402
from app.pipeline.step4_assembler import assemble_final_video  # noqa: E402
from app.pipeline.step4_qa import evaluate_shot_qa  # noqa: E402
from app.storage import create_project, get_project_dir, save_project  # noqa: E402


def _make_contact_sheet(sbs_mp4: Path, out_jpg: Path, panels: int = 6, max_sec: float | None = None) -> None:
    cap = cv2.VideoCapture(str(sbs_mp4))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1)
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    max_frame = max(0, total - 1)
    if max_sec is not None and max_sec > 0.1:
        max_frame = min(max_frame, max(1, int(round(max_sec * fps)) - 1))
    idxs = np.linspace(0, max_frame, panels, dtype=int)
    tiles = []
    tile_w = 420
    tile_h: int | None = None
    for idx in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
        ok, fr = cap.read()
        if ok and fr is not None:
            if tile_h is None:
                fh, fw = fr.shape[:2]
                tile_h = max(180, int(round(tile_w * (fh / float(max(1, fw))))))
            tile = cv2.resize(fr, (tile_w, tile_h), interpolation=cv2.INTER_AREA)
            cv2.rectangle(tile, (0, 0), (tile_w, 30), (15, 18, 28), -1)
            cv2.putText(
                tile,
                f"t={idx / fps:.2f}s | L: Source vs R: Flow Remake",
                (10, 21),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.50,
                (240, 248, 255),
                1,
                cv2.LINE_AA,
            )
            tiles.append(tile)
    cap.release()
    if len(tiles) == panels:
        rows = [np.hstack(tiles[i:i + 3]) for i in range(0, panels, 3)]
        cv2.imwrite(str(out_jpg), np.vstack(rows))


def main() -> None:
    parser = argparse.ArgumentParser(description="Closed-loop Flow Remake Studio self-eval via local browser (hualun-flow).")
    parser.add_argument("--video", required=True, help="Path to source short video (.mp4/.mov)")
    parser.add_argument("--model", required=True, help="Path to target model reference image")
    parser.add_argument("--garment", required=True, help="Path to target garment/product front image")
    parser.add_argument("--garment-back", default=None, help="Optional path to garment back image (for 180° turns)")
    parser.add_argument("--product-detail", default=None, help="Optional path to garment/product close-up detail image")
    parser.add_argument("--background", default=None, help="Optional path to target background photo (omit to preserve source background + auto-remove watermarks)")
    parser.add_argument("--model-desc", default="年轻亚洲女穿搭博主，自然清透妆容，精准还原参考图人脸")
    parser.add_argument("--garment-desc", default="参考图待售服装（严格锁定版型、纽扣、领口、颜色与面料纹理）")
    parser.add_argument("--background-desc", default="参考图真实自然光手机实拍背景（匹配自然光影与景深虚化）")
    parser.add_argument("--image-model", default="Nano Banana 3", help="Google Flow image model name")
    parser.add_argument("--video-model", default="Omni 1.2 Flash", help="Google Flow video model name")
    parser.add_argument("--resolution", choices=("360", "720"), default="360", help="Draft generation resolution (360 saves credits)")
    parser.add_argument("--output-resolution", choices=("360", "720", "1080"), default="360", help="Download resolution")
    parser.add_argument("--max-image-credits", type=int, default=20, help="Max credits allowed per keyframe edit")
    parser.add_argument("--max-video-credits", type=int, default=50, help="Max credits allowed per shot video")
    parser.add_argument("--two-pass", action="store_true", help="Force Two-Pass 1:1 Ultra-Lock (Pass 1 foreground -> Pass 2 background)")
    parser.add_argument("--auto-two-pass-retry", action="store_true", help="Automatically retry with Two-Pass lock if Single-Pass QA camera_fidelity < 72 or |timing_offset| >= 400ms")
    parser.add_argument("--max-shots", type=int, default=0, help="Limit number of shots to run (0 = all shots)")
    parser.add_argument("--tab", default=None, help="Existing Flow browser tab label (e.g. p1)")
    parser.add_argument("--run-name", default=None, help="Custom evaluation run name")
    args = parser.parse_args()

    # 1. Verify local browser connection first
    st = get_hualun_status()
    print("[BROWSER STATUS]", json.dumps(st, ensure_ascii=False))
    if not st["ready"]:
        print("\n❌ 本地浏览器未就绪！请先双击运行 `launch_chrome_for_flow.bat` 并登录 https://flow.google.com/ 后重试。")
        sys.exit(2)

    run_name = args.run_name or f"AutoEval_{time.strftime('%Y%m%d_%H%M%S')}"
    proj = create_project(name=run_name)
    pdir = get_project_dir(proj.project_id)

    shutil.copy2(args.video, pdir / "source" / "original.mp4")
    proj.source_video_path = "source/original.mp4"
    shutil.copy2(args.model, pdir / "assets" / f"model{Path(args.model).suffix or '.jpg'}")
    proj.assets.model_image_path = f"assets/model{Path(args.model).suffix or '.jpg'}"
    shutil.copy2(args.garment, pdir / "assets" / f"garment_front{Path(args.garment).suffix or '.jpg'}")
    proj.assets.garment_front_path = f"assets/garment_front{Path(args.garment).suffix or '.jpg'}"
    if args.garment_back:
        shutil.copy2(args.garment_back, pdir / "assets" / f"garment_back{Path(args.garment_back).suffix or '.jpg'}")
        proj.assets.garment_back_path = f"assets/garment_back{Path(args.garment_back).suffix or '.jpg'}"
    if args.product_detail:
        shutil.copy2(args.product_detail, pdir / "assets" / f"product_detail{Path(args.product_detail).suffix or '.jpg'}")
        proj.assets.product_detail_path = f"assets/product_detail{Path(args.product_detail).suffix or '.jpg'}"
    if args.background:
        shutil.copy2(args.background, pdir / "assets" / f"background{Path(args.background).suffix or '.jpg'}")
        proj.assets.background_image_path = f"assets/background{Path(args.background).suffix or '.jpg'}"
    proj.assets.model_desc = args.model_desc
    proj.assets.garment_desc = args.garment_desc
    proj.assets.background_desc = args.background_desc

    # Step 1
    meta, shots = analyze_video_step1(pdir / proj.source_video_path, pdir)
    proj.video_meta = meta
    proj.shots = shots
    proj.assets.aspect_ratio = "9:16" if meta.height >= meta.width else "16:9"
    generate_all_prompts(proj)
    if get_api_key():
        print("[STEP 1B] Running Gemini VLM shot choreography enrichment...")
        enrich_shot_prompts_with_vlm(proj, pdir)
    save_project(proj)

    target_shots = proj.shots[: args.max_shots] if args.max_shots > 0 else proj.shots
    print(f"[STEP 1] Detected {len(proj.shots)} shots; evaluating {len(target_shots)} shot(s)...")

    active_tab = args.tab
    total_credits = 0
    vlm_hook = run_gemini_vlm_qa if get_api_key() else None

    for shot in target_shots:
        print(f"\n[STEP 2] Browser Flow keyframe edit -> {shot.shot_id} ({args.image_model})...")
        kf_res = edit_keyframe_via_hualun(
            proj,
            shot,
            pdir,
            frame_role="start",
            model=args.image_model,
            max_credits=args.max_image_credits,
            tab=active_tab,
        )
        active_tab = kf_res["tab"]
        total_credits += int(kf_res.get("credits", 0))
        shot.edited_start_frame_path = kf_res["rel_path"]
        save_project(proj)
        print(f"  -> Keyframe saved: {shot.edited_start_frame_path} (credits={kf_res['credits']})")

        print(f"[STEP 3] Browser Flow 1:1 video edit -> {shot.shot_id} ({args.video_model}, {args.resolution}p -> {args.output_resolution}p, two_pass={args.two_pass})...")
        vid_res = generate_shot_video_via_hualun(
            proj,
            shot,
            pdir,
            model=args.video_model,
            resolution=args.resolution,
            output_resolution=args.output_resolution,
            max_credits=args.max_video_credits,
            two_pass=args.two_pass,
            tab=active_tab,
        )
        active_tab = vid_res["tab"]
        shot_credits = int(vid_res.get("credits", 0))
        total_credits += shot_credits
        shot.generated_clip_path = vid_res["rel_path"]

        print(f"[STEP 4A] Running Optical Flow + Timing Offset + VLM QA on {shot.shot_id}...")
        shot.qa = evaluate_shot_qa(proj, shot, pdir, vlm_hook=vlm_hook)
        save_project(proj)
        print(
            f"  -> QA {shot.shot_id}: cam={shot.qa.camera_fidelity_score}, anchor={shot.qa.visual_anchor_score}, "
            f"offset={shot.qa.timing_offset_ms:+.1f}ms, passed={shot.qa.passed} | issues={shot.qa.issues}"
        )

        # Auto-upgrade to Two-Pass 1:1 Ultra-Lock when Single-Pass QA drifts and credit budget permits
        if (
            args.auto_two_pass_retry
            and not args.two_pass
            and proj.assets.background_image_path
            and (shot.qa.camera_fidelity_score < 72.0 or abs(shot.qa.timing_offset_ms) >= 400.0)
            and (args.max_video_credits - shot_credits) >= 6
        ):
            print(f"  [AUTO-RETRY] QA cam={shot.qa.camera_fidelity_score} / offset={shot.qa.timing_offset_ms:+.1f}ms -> upgrading {shot.shot_id} to Two-Pass 1:1 Lock...")
            prev_clip = pdir / "flow_outputs" / f"{shot.shot_id}_single_pass_backup.mp4"
            shutil.copy2(pdir / shot.generated_clip_path, prev_clip)
            prev_qa = shot.qa
            try:
                tp_res = generate_shot_video_via_hualun(
                    proj,
                    shot,
                    pdir,
                    model=args.video_model,
                    resolution=args.resolution,
                    output_resolution=args.output_resolution,
                    max_credits=args.max_video_credits - shot_credits,
                    two_pass=True,
                    tab=active_tab,
                )
                total_credits += int(tp_res.get("credits", 0))
                shot.generated_clip_path = tp_res["rel_path"]
                new_qa = evaluate_shot_qa(proj, shot, pdir, vlm_hook=vlm_hook)
                if new_qa.camera_fidelity_score >= prev_qa.camera_fidelity_score:
                    shot.qa = new_qa
                    print(f"  -> Two-Pass ACCEPTED: cam={new_qa.camera_fidelity_score} (was {prev_qa.camera_fidelity_score}), offset={new_qa.timing_offset_ms:+.1f}ms")
                else:
                    shutil.copy2(prev_clip, pdir / shot.generated_clip_path)
                    shot.qa = prev_qa
                    print(f"  -> Kept Single-Pass (cam={prev_qa.camera_fidelity_score} > Two-Pass {new_qa.camera_fidelity_score})")
                save_project(proj)
            except Exception as retry_err:
                shutil.copy2(prev_clip, pdir / shot.generated_clip_path)
                shot.qa = prev_qa
                print(f"  -> Two-Pass retry skipped/failed: {retry_err}")
        if shot.qa.vlm_notes:
            print(f"  -> VLM QA: {shot.qa.vlm_notes}")

    print("\n[STEP 4B] Assembling final 1:1 video (DTW motion sync + camera trajectory lock + transitions)...")
    final_rel, sbs_rel = assemble_final_video(
        proj,
        pdir,
        RenderSettings(
            audio_mode="original",
            timing_mode="motion_dtw",
            lock_camera_trajectory=True,
            target_fps=24,
            preserve_transitions=True,
            add_side_by_side=True,
        ),
    )
    proj.final_video_path = final_rel
    proj.side_by_side_path = sbs_rel
    save_project(proj)

    out_sheet = pdir / "exports" / "eval_sbs_contact_sheet.jpg"
    eval_max_sec = sum(s.duration_sec for s in target_shots) if (args.max_shots > 0 and len(target_shots) < len(proj.shots)) else None
    if sbs_rel:
        _make_contact_sheet(pdir / sbs_rel, out_sheet, panels=6, max_sec=eval_max_sec)

    # Also compute post-assembly QA on the DTW + camera-locked final shot slice so eval_report.json
    # proves quantitative improvement after Step 4B alignment!
    assembled_shot_qa = {}
    if len(target_shots) == 1 and final_rel:
        s0 = target_shots[0]
        orig_gen = s0.generated_clip_path
        try:
            s0.generated_clip_path = final_rel
            post_qa = evaluate_shot_qa(proj, s0, pdir, vlm_hook=None)
            assembled_shot_qa[s0.shot_id] = post_qa.model_dump()
        finally:
            s0.generated_clip_path = orig_gen

    report = {
        "project_id": proj.project_id,
        "total_credits_spent": total_credits,
        "final_video": str(pdir / final_rel),
        "side_by_side_video": str(pdir / sbs_rel) if sbs_rel else None,
        "contact_sheet": str(out_sheet) if out_sheet.exists() else None,
        "shots": [
            {
                "shot_id": s.shot_id,
                "camera": s.camera.motion_type,
                "transition_out": s.transition_out.transition_type if s.transition_out else None,
                "qa": s.qa.model_dump(),
                "post_assembly_qa": assembled_shot_qa.get(s.shot_id),
            }
            for s in target_shots
        ],
    }
    report_path = pdir / "exports" / "eval_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ CLOSED-LOOP EVAL COMPLETE! Total credits: {total_credits}")
    print(f"   Contact sheet : {out_sheet}")
    print(f"   JSON Report   : {report_path}")
    print(f"   Final MP4     : {pdir / final_rel}")


if __name__ == "__main__":
    main()

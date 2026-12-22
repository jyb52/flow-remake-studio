from __future__ import annotations

"""
Step 4B: Millisecond-Exact Rhythm Alignment, Physics-Based Transition Synthesis & Audio Muxing.

Renders the final 1:1 replicated video by:
  1. Loading each shot's generated clip (or falling back to original shot if user hasn't uploaded one yet,
     making iterative previewing super fast!).
  2. Normalizing resolution (center-crop cover fit to target WxH) and FPS.
  3. Time-aligning each shot to the EXACT frame count of the original shot (speed-match or trim/pad).
  4. Synthesizing realistic transitions at every cut boundary (whip-pan directional motion blur,
     radial zoom burst, fade-black occlusion, flash-white beat drop, cross-dissolve, or hard cut).
  5. Encoding web-ready H.264 MP4 and muxing the original video's lossless audio track.
  6. Optionally rendering a synchronized Left-vs-Right (原片 vs 复刻) comparison video.
"""

from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from ..models import ProjectData, RenderSettings, ShotInfo, TransitionType
from .step1_analyzer import run_cmd


def _cover_resize(frame: np.ndarray, target_w: int, target_h: int) -> np.ndarray:
    """Aspect-ratio preserving center-crop resize (no stretching, no black bars)."""
    h, w = frame.shape[:2]
    if w == target_w and h == target_h:
        return frame
    scale = max(target_w / float(w), target_h / float(h))
    nw = max(target_w, int(round(w * scale)))
    nh = max(target_h, int(round(h * scale)))
    resized = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LANCZOS4 if scale > 1.0 else cv2.INTER_AREA)
    x0 = (nw - target_w) // 2
    y0 = (nh - target_h) // 2
    return resized[y0:y0 + target_h, x0:x0 + target_w]


def _load_aligned_frames(
    video_path: Path,
    target_frames: int,
    target_w: int,
    target_h: int,
    timing_mode: str = "speed_match",
) -> List[np.ndarray]:
    """Read clip and align it to exact `target_frames` frames at `(target_w, target_h)`."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open clip: {video_path}")

    raw: List[np.ndarray] = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        raw.append(_cover_resize(frame, target_w, target_h))
    cap.release()

    if not raw:
        raise RuntimeError(f"Clip contains 0 readable frames: {video_path}")

    target_frames = max(2, target_frames)
    src_n = len(raw)

    if timing_mode == "trim_pad":
        if src_n >= target_frames:
            return raw[:target_frames]
        return raw + [raw[-1].copy() for _ in range(target_frames - src_n)]

    # Default: smooth speed_match across the exact frame budget so the full gesture hits the exact beat
    indices = np.linspace(0, src_n - 1, target_frames)
    aligned: List[np.ndarray] = []
    for idx_f in indices:
        i0 = int(np.floor(idx_f))
        i1 = min(src_n - 1, i0 + 1)
        alpha = float(idx_f - i0)
        if alpha < 0.05 or i0 == i1:
            aligned.append(raw[i0].copy())
        elif alpha > 0.95:
            aligned.append(raw[i1].copy())
        else:
            blended = cv2.addWeighted(raw[i0], 1.0 - alpha, raw[i1], alpha, 0.0)
            aligned.append(blended)
    return aligned


def _directional_motion_blur(img: np.ndarray, kernel_size: int, axis: str = "horizontal") -> np.ndarray:
    k = max(3, int(kernel_size) | 1)
    kernel = np.zeros((k, k), dtype=np.float32)
    if axis == "horizontal":
        kernel[k // 2, :] = 1.0 / k
    else:
        kernel[:, k // 2] = 1.0 / k
    return cv2.filter2D(img, -1, kernel)


def _radial_zoom_blur(img: np.ndarray, strength: float, zoom_in: bool = True) -> np.ndarray:
    """Fast multi-sample radial zoom blur simulating camera zoom-burst transition."""
    h, w = img.shape[:2]
    cx, cy = w * 0.5, h * 0.5
    acc = img.astype(np.float32)
    samples = 5
    for s in range(1, samples):
        frac = (s / float(samples)) * strength
        scale = (1.0 + frac * 0.28) if zoom_in else max(0.72, 1.0 - frac * 0.22)
        M = cv2.getRotationMatrix2D((cx, cy), 0.0, scale)
        warped = cv2.warpAffine(img, M, (w, h), borderMode=cv2.BORDER_REFLECT_101)
        acc += warped.astype(np.float32)
    return np.clip(acc / float(samples), 0, 255).astype(np.uint8)


def _apply_transition_pair(
    frames_a: List[np.ndarray],
    frames_b: List[np.ndarray],
    t_type: TransitionType,
    duration_ms: int,
    fps: int,
) -> Tuple[List[np.ndarray], List[np.ndarray]]:
    """
    Modify tail of `frames_a` and head of `frames_b` in-place (preserving TOTAL frame count 1:1!)
    to synthesize realistic short-video transitions without drifting audio timestamps!
    """
    if t_type == "hard_cut" or duration_ms <= 0:
        return frames_a, frames_b

    half_n = max(2, int(round((duration_ms / 1000.0) * fps * 0.5)))
    half_n = min(half_n, len(frames_a) // 3, len(frames_b) // 3)
    if half_n < 2:
        return frames_a, frames_b

    h, w = frames_a[0].shape[:2]
    a_tail_start = len(frames_a) - half_n

    if t_type == "fade_black":
        for k in range(half_n):
            p = (k + 1) / float(half_n)  # 0 -> 1 (dark)
            frames_a[a_tail_start + k] = (frames_a[a_tail_start + k].astype(np.float32) * (1.0 - p)).astype(np.uint8)
            p_in = (k + 1) / float(half_n)  # 0 -> 1 (bright)
            frames_b[k] = (frames_b[k].astype(np.float32) * p_in).astype(np.uint8)

    elif t_type == "flash_white":
        white = np.full((h, w, 3), 255, dtype=np.uint8)
        for k in range(half_n):
            p = ((k + 1) / float(half_n)) ** 1.5
            frames_a[a_tail_start + k] = cv2.addWeighted(frames_a[a_tail_start + k], 1.0 - p, white, p, 0.0)
            p_in = ((half_n - k) / float(half_n)) ** 1.5
            frames_b[k] = cv2.addWeighted(frames_b[k], 1.0 - p_in, white, p_in, 0.0)

    elif t_type == "cross_dissolve":
        for k in range(half_n):
            # Symmetrical dissolve centered on cut boundary, zero duration loss
            alpha_a = 0.5 * ((k + 1) / float(half_n))
            frames_a[a_tail_start + k] = cv2.addWeighted(
                frames_a[a_tail_start + k], 1.0 - alpha_a, frames_b[k], alpha_a, 0.0
            )
            alpha_b = 0.5 * ((half_n - k) / float(half_n))
            frames_b[k] = cv2.addWeighted(
                frames_b[k], 1.0 - alpha_b, frames_a[a_tail_start + k], alpha_b, 0.0
            )

    elif t_type in ("whip_pan_left", "whip_pan_right", "whip_pan_up", "whip_pan_down"):
        axis = "horizontal" if t_type in ("whip_pan_left", "whip_pan_right") else "vertical"
        sign = -1.0 if t_type in ("whip_pan_right", "whip_pan_down") else 1.0
        max_blur = max(15, int((w if axis == "horizontal" else h) * 0.065))

        for k in range(half_n):
            # Outgoing tail accelerates into directional whip
            p = ((k + 1) / float(half_n)) ** 1.6
            blur_k = max(5, int(max_blur * p))
            fa = _directional_motion_blur(frames_a[a_tail_start + k], blur_k, axis=axis)
            fb_peek = _directional_motion_blur(frames_b[0], blur_k, axis=axis)

            if axis == "horizontal":
                shift = int(round(w * 0.5 * p))
                canvas = np.zeros_like(fa)
                if sign < 0:  # whip right -> images slide left
                    canvas[:, :w - shift] = fa[:, shift:]
                    if shift > 0:
                        canvas[:, w - shift:] = fb_peek[:, :shift]
                else:  # whip left -> images slide right
                    canvas[:, shift:] = fa[:, :w - shift]
                    if shift > 0:
                        canvas[:, :shift] = fb_peek[:, w - shift:]
                frames_a[a_tail_start + k] = canvas
            else:
                shift = int(round(h * 0.5 * p))
                canvas = np.zeros_like(fa)
                if sign < 0:
                    canvas[:h - shift, :] = fa[shift:, :]
                    if shift > 0:
                        canvas[h - shift:, :] = fb_peek[:shift, :]
                else:
                    canvas[shift:, :] = fa[:h - shift, :]
                    if shift > 0:
                        canvas[:shift, :] = fb_peek[h - shift:, :]
                frames_a[a_tail_start + k] = canvas

        for k in range(half_n):
            # Incoming head decelerates out of directional whip
            p = ((half_n - k) / float(half_n)) ** 1.6
            blur_k = max(5, int(max_blur * p))
            fb = _directional_motion_blur(frames_b[k], blur_k, axis=axis)
            fa_peek = _directional_motion_blur(frames_a[-1], blur_k, axis=axis)

            if axis == "horizontal":
                shift = int(round(w * 0.5 * p))
                canvas = np.zeros_like(fb)
                if sign < 0:
                    canvas[:, shift:] = fb[:, :w - shift]
                    if shift > 0:
                        canvas[:, :shift] = fa_peek[:, w - shift:]
                else:
                    canvas[:, :w - shift] = fb[:, shift:]
                    if shift > 0:
                        canvas[:, w - shift:] = fa_peek[:, :shift]
                frames_b[k] = canvas
            else:
                shift = int(round(h * 0.5 * p))
                canvas = np.zeros_like(fb)
                if sign < 0:
                    canvas[shift:, :] = fb[:h - shift, :]
                    if shift > 0:
                        canvas[:shift, :] = fa_peek[h - shift:, :]
                else:
                    canvas[:h - shift, :] = fb[shift:, :]
                    if shift > 0:
                        canvas[h - shift:, :] = fa_peek[:shift, :]
                frames_b[k] = canvas

    elif t_type in ("zoom_in_burst", "zoom_out_burst"):
        zoom_in = t_type == "zoom_in_burst"
        for k in range(half_n):
            p = ((k + 1) / float(half_n)) ** 1.4
            frames_a[a_tail_start + k] = _radial_zoom_blur(frames_a[a_tail_start + k], strength=p, zoom_in=zoom_in)
            p_in = ((half_n - k) / float(half_n)) ** 1.4
            frames_b[k] = _radial_zoom_blur(frames_b[k], strength=p_in, zoom_in=not zoom_in)

    return frames_a, frames_b


def assemble_final_video(
    project: ProjectData,
    project_dir: Path,
    settings: Optional[RenderSettings] = None,
) -> Tuple[str, Optional[str]]:
    """
    Assemble all shots with exact original timing, synthesized transitions, and original audio.
    Returns `(final_video_rel_path, side_by_side_rel_path)`.
    """
    if not project.shots or not project.video_meta:
        raise ValueError("请先完成第 1 步视频拆镜分析")

    cfg = settings or project.render_settings
    fps = max(15, min(60, cfg.target_fps))
    target_w = cfg.target_width or project.video_meta.width
    target_h = cfg.target_height or project.video_meta.height
    # Ensure even dimensions for H.264 yuv420p
    target_w = (target_w // 2) * 2
    target_h = (target_h // 2) * 2

    shot_frame_lists: List[List[np.ndarray]] = []
    for shot in project.shots:
        # Use uploaded Google Flow clip if present, otherwise fall back to original shot so user can preview partial progress
        clip_rel = shot.generated_clip_path or shot.clip_path
        if not clip_rel or not (project_dir / clip_rel).exists():
            raise FileNotFoundError(f"镜头 {shot.shot_id} 缺少视频素材")

        n_frames = max(2, int(round(shot.duration_sec * fps)))
        frames = _load_aligned_frames(
            project_dir / clip_rel,
            target_frames=n_frames,
            target_w=target_w,
            target_h=target_h,
            timing_mode=cfg.timing_mode,
        )
        shot_frame_lists.append(frames)

    # Apply transitions across all shot boundaries while strictly keeping total frame count 1:1
    if cfg.preserve_transitions:
        for i in range(len(shot_frame_lists) - 1):
            trans = project.shots[i].transition_out
            if trans and trans.transition_type != "hard_cut":
                shot_frame_lists[i], shot_frame_lists[i + 1] = _apply_transition_pair(
                    shot_frame_lists[i],
                    shot_frame_lists[i + 1],
                    t_type=trans.transition_type,
                    duration_ms=trans.duration_ms or 240,
                    fps=fps,
                )

    exports_dir = project_dir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    raw_avi = exports_dir / "assembled_raw.mp4"
    final_rel = "exports/final_remake.mp4"
    final_abs = project_dir / final_rel

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(raw_avi), fourcc, float(fps), (target_w, target_h))
    if not writer.isOpened():
        raise RuntimeError("OpenCV VideoWriter failed to initialize")

    for frames in shot_frame_lists:
        for fr in frames:
            writer.write(fr)
    writer.release()

    # Re-encode to browser-compatible H.264 and mux audio
    audio_abs = (
        project_dir / project.video_meta.audio_path
        if (cfg.audio_mode == "original" and project.video_meta.audio_path)
        else None
    )

    if audio_abs and audio_abs.exists():
        run_cmd([
            "ffmpeg", "-y",
            "-i", str(raw_avi),
            "-i", str(audio_abs),
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            "-movflags", "+faststart",
            str(final_abs),
        ])
    else:
        run_cmd([
            "ffmpeg", "-y",
            "-i", str(raw_avi),
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-an",
            "-movflags", "+faststart",
            str(final_abs),
        ])

    raw_avi.unlink(missing_ok=True)

    # Optional side-by-side comparison (Original Left | Replicated Right)
    sbs_rel: Optional[str] = None
    if cfg.add_side_by_side and project.source_video_path and (project_dir / project.source_video_path).exists():
        sbs_rel = "exports/side_by_side_compare.mp4"
        sbs_abs = project_dir / sbs_rel
        # Scale both halves to half width (or clean height<=960) so browser playback is buttery smooth
        half_h = min(960, (target_h // 2) * 2)
        half_w = max(240, (int(round(half_h * (target_w / float(target_h)))) // 2) * 2)
        filter_complex = (
            f"[0:v]scale={half_w}:{half_h}:force_original_aspect_ratio=increase,"
            f"crop={half_w}:{half_h},setsar=1[left];"
            f"[1:v]scale={half_w}:{half_h}:force_original_aspect_ratio=increase,"
            f"crop={half_w}:{half_h},setsar=1[right];"
            f"[left][right]hstack=inputs=2[v]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-i", str(project_dir / project.source_video_path),
            "-i", str(final_abs),
        ]
        if audio_abs and audio_abs.exists():
            cmd += ["-i", str(audio_abs)]
        cmd += [
            "-filter_complex", filter_complex,
            "-map", "[v]",
        ]
        if audio_abs and audio_abs.exists():
            cmd += ["-map", "2:a:0", "-c:a", "aac", "-b:a", "160k"]
        else:
            cmd += ["-an"]
        cmd += [
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-shortest",
            "-movflags", "+faststart",
            str(sbs_abs),
        ]
        run_cmd(cmd)

    return final_rel, sbs_rel

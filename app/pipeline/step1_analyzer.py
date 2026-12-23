from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from ..models import CameraMetrics, CameraMotionType, ShotInfo, TransitionInfo, TransitionType, VideoMeta


CAMERA_LABELS: dict[CameraMotionType, Tuple[str, str]] = {
    "static": ("固定机位", "locked-off static tripod camera, steady framing with zero drift"),
    "push_in": ("缓慢推进 (Push-in)", "smooth cinematic dolly push-in towards the subject, keeping subject centered"),
    "pull_out": ("缓慢拉远 (Pull-out)", "smooth cinematic dolly pull-out revealing full outfit and surrounding environment"),
    "pan_left": ("向左横移/摇镜 (Pan Left)", "smooth horizontal camera pan to the left tracking the subject"),
    "pan_right": ("向右横移/摇镜 (Pan Right)", "smooth horizontal camera pan to the right tracking the subject"),
    "tilt_up": ("向上仰摇 (Tilt Up)", "smooth vertical camera tilt upward from shoes and hemline up to face"),
    "tilt_down": ("向下俯摇 (Tilt Down)", "smooth vertical camera tilt downward from face down to full outfit details"),
    "handheld_follow": ("手持跟拍 (Handheld Follow)", "natural handheld tracking camera following the subject's stride with subtle organic motion"),
    "whip_pan_left": ("快速左甩镜 (Whip Pan Left)", "energetic fast whip-pan to the left with dynamic motion blur"),
    "whip_pan_right": ("快速右甩镜 (Whip Pan Right)", "energetic fast whip-pan to the right with dynamic motion blur"),
    "dynamic_orbit": ("环绕运镜 (Orbit / Multi-axis)", "smooth dynamic arcing orbit camera movement around the subject showcasing 3D silhouette"),
}

TRANSITION_LABELS: dict[TransitionType, str] = {
    "hard_cut": "卡点硬切 (Hard Cut)",
    "whip_pan_left": "左甩镜转场 (Whip Pan Left)",
    "whip_pan_right": "右甩镜转场 (Whip Pan Right)",
    "whip_pan_up": "上甩镜转场 (Whip Pan Up)",
    "whip_pan_down": "下甩镜转场 (Whip Pan Down)",
    "zoom_in_burst": "急推变焦转场 (Zoom-In Burst)",
    "zoom_out_burst": "急拉变焦转场 (Zoom-Out Burst)",
    "fade_black": "黑屏/遮挡转场 (Fade / Occlusion Black)",
    "flash_white": "闪白变装转场 (Flash White)",
    "cross_dissolve": "叠化转场 (Cross Dissolve)",
}


def run_cmd(cmd: List[str]) -> str:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-1500:]}")
    return proc.stdout


def probe_video(video_path: Path) -> VideoMeta:
    out = run_cmd([
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ])
    info = json.loads(out)
    v_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v_stream:
        raise ValueError("No video stream found in uploaded file")

    width = int(v_stream["width"])
    height = int(v_stream["height"])
    # Handle rotation metadata if present
    rotation = 0
    for sd in v_stream.get("side_data_list", []):
        if "rotation" in sd:
            rotation = abs(int(sd["rotation"]))
    if rotation in (90, 270):
        width, height = height, width

    fps_raw = v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "30/1"
    num, den = fps_raw.split("/") if "/" in fps_raw else (fps_raw, "1")
    fps = float(num) / float(den) if float(den) > 0 else 30.0
    if fps <= 0 or fps > 120:
        fps = 30.0

    duration = float(info.get("format", {}).get("duration") or v_stream.get("duration") or 0.0)
    nb_frames = int(v_stream.get("nb_frames") or round(duration * fps))

    return VideoMeta(
        filename=video_path.name,
        width=width,
        height=height,
        fps=round(fps, 3),
        frame_count=max(nb_frames, 1),
        duration_sec=round(duration, 3),
        has_audio=a_stream is not None,
    )


def extract_audio(video_path: Path, project_dir: Path) -> Optional[str]:
    audio_rel = "source/original_audio.wav"
    audio_abs = project_dir / audio_rel
    try:
        run_cmd([
            "ffmpeg", "-y",
            "-i", str(video_path),
            "-vn",
            "-acodec", "pcm_s16le",
            "-ar", "44100",
            "-ac", "2",
            str(audio_abs),
        ])
        if audio_abs.exists() and audio_abs.stat().st_size > 1000:
            return audio_rel
    except RuntimeError:
        return None
    return None


def _compute_frame_features(video_path: Path, target_width: int = 224):
    """Read video frames resized to target_width and extract per-frame visual & flow statistics."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV failed to open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frames_gray: List[np.ndarray] = []
    histograms: List[np.ndarray] = []
    mean_luma: List[float] = []

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        scale = target_width / float(w)
        new_h = max(32, int(round(h * scale)))
        small = cv2.resize(frame, (target_width, new_h), interpolation=cv2.INTER_AREA)

        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [24, 16], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)

        frames_gray.append(gray)
        histograms.append(hist)
        mean_luma.append(float(np.mean(gray)))

    cap.release()
    n = len(frames_gray)
    if n < 2:
        raise ValueError("Video has fewer than 2 readable frames")

    hist_diffs = np.zeros(n, dtype=np.float32)
    pix_diffs = np.zeros(n, dtype=np.float32)
    flow_dx = np.zeros(n, dtype=np.float32)
    flow_dy = np.zeros(n, dtype=np.float32)
    flow_zoom = np.zeros(n, dtype=np.float32)
    flow_mag = np.zeros(n, dtype=np.float32)
    subject_mag = np.zeros(n, dtype=np.float32)
    spatial_motion = np.zeros((n, 9), dtype=np.float32)
    spatial_flow = np.zeros((n, 27), dtype=np.float32)

    h_s, w_s = frames_gray[0].shape[:2]
    yy, xx = np.mgrid[0:h_s, 0:w_s].astype(np.float32)
    cx, cy = w_s * 0.5, h_s * 0.5
    rx = xx - cx
    ry = yy - cy
    rnorm = np.sqrt(rx * rx + ry * ry) + 1e-5
    ux = rx / rnorm
    uy = ry / rnorm
    # Mask outer ring for zoom estimation (background reveals camera zoom better than center)
    ring_mask = rnorm > (min(w_s, h_s) * 0.24)
    # Perimeter background mask excludes central standing-subject corridor so foreground arm/body motion
    # never contaminates true camera pan/tilt/static classification
    subject_box = (
        (xx >= w_s * 0.22) & (xx <= w_s * 0.78)
        & (yy >= h_s * 0.14) & (yy <= h_s * 0.94)
    )
    bg_mask = ~subject_box

    # Precompute 3x3 spatial cell slices for body-pose / action-beat motion descriptors
    y_edges = [0, h_s // 3, (2 * h_s) // 3, h_s]
    x_edges = [0, w_s // 3, (2 * w_s) // 3, w_s]

    for i in range(1, n):
        # Histogram distance (0 = identical, 1 = completely different)
        corr = cv2.compareHist(histograms[i - 1], histograms[i], cv2.HISTCMP_CORREL)
        hist_diffs[i] = float(max(0.0, 1.0 - corr))
        pix_diffs[i] = float(np.mean(np.abs(frames_gray[i].astype(np.float32) - frames_gray[i - 1].astype(np.float32))) / 255.0)

        flow = cv2.calcOpticalFlowFarneback(
            frames_gray[i - 1],
            frames_gray[i],
            None,
            pyr_scale=0.5,
            levels=3,
            winsize=13,
            iterations=2,
            poly_n=5,
            poly_sigma=1.1,
            flags=0,
        )
        fx = flow[..., 0]
        fy = flow[..., 1]
        mag = np.sqrt(fx * fx + fy * fy)

        # Separate textured background pixels from flat textureless walls/sky using spatial image gradient
        # (unlike `mag > 0.25`, gradient masking keeps static textured backgrounds so static tripods read 0.0!)
        gx = cv2.Sobel(frames_gray[i - 1], cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(frames_gray[i - 1], cv2.CV_32F, 0, 1, ksize=3)
        textured = (gx * gx + gy * gy) > (18.0 * 18.0)

        bg_tex = bg_mask & textured
        if int(np.sum(bg_tex)) >= 40:
            cam_mask = bg_tex
        elif int(np.sum(textured)) >= 40:
            cam_mask = textured
        else:
            cam_mask = np.ones_like(textured, dtype=bool)

        flow_dx[i] = float(np.median(fx[cam_mask]))
        flow_dy[i] = float(np.median(fy[cam_mask]))
        flow_mag[i] = float(np.median(mag[cam_mask]))

        # Radial divergence after subtracting translation -> positive = push_in, negative = pull_out
        fx_res = fx - flow_dx[i]
        fy_res = fy - flow_dy[i]
        radial = fx_res * ux + fy_res * uy
        zoom_mask = ring_mask & cam_mask
        if int(np.sum(zoom_mask)) >= 30:
            flow_zoom[i] = float(np.median(radial[zoom_mask]))
        elif np.any(ring_mask & textured):
            flow_zoom[i] = float(np.median(radial[ring_mask & textured]))
        elif np.any(ring_mask):
            flow_zoom[i] = float(np.median(radial[ring_mask]))
        else:
            flow_zoom[i] = 0.0

        # Foreground / subject motion energy (residual flow inside central subject box after camera cancellation)
        sub_res_mag = np.sqrt(fx_res[subject_box] ** 2 + fy_res[subject_box] ** 2)
        subject_mag[i] = float(np.percentile(sub_res_mag, 75)) if sub_res_mag.size else float(np.mean(mag))

        # 3x3 signed directional residual flow grid (fx_res, fy_res, mag_res) + unsigned magnitude grid:
        # distinguishes arm-up vs arm-down, turn-left vs turn-right, step-forward vs step-back even on static tripods!
        res_mag_full = np.sqrt(fx_res * fx_res + fy_res * fy_res)
        cell_idx = 0
        for r in range(3):
            for c in range(3):
                ys = slice(y_edges[r], y_edges[r + 1])
                xs = slice(x_edges[c], x_edges[c + 1])
                cell_m = mag[ys, xs]
                spatial_motion[i, cell_idx] = float(np.mean(cell_m)) if cell_m.size else 0.0
                if cell_m.size:
                    base = cell_idx * 3
                    spatial_flow[i, base] = float(np.mean(fx_res[ys, xs]))
                    spatial_flow[i, base + 1] = float(np.mean(fy_res[ys, xs]))
                    spatial_flow[i, base + 2] = float(np.mean(res_mag_full[ys, xs]))
                cell_idx += 1

    # Multi-frame cross-boundary histogram distance to catch whip-pan / zoom-burst / dissolve transitions
    # where single-frame hist_diffs are smeared across 4-10 motion-blurred frames
    span = max(3, int(round(fps * 0.20)))
    span_hist_diffs = np.zeros(n, dtype=np.float32)
    for i in range(span, n - span):
        corr_span = cv2.compareHist(histograms[i - span], histograms[i + span], cv2.HISTCMP_CORREL)
        span_hist_diffs[i] = float(max(0.0, 1.0 - corr_span))

    return {
        "fps": fps,
        "frame_count": n,
        "mean_luma": np.array(mean_luma, dtype=np.float32),
        "hist_diffs": hist_diffs,
        "span_hist_diffs": span_hist_diffs,
        "pix_diffs": pix_diffs,
        "flow_dx": flow_dx,
        "flow_dy": flow_dy,
        "flow_zoom": flow_zoom,
        "flow_mag": flow_mag,
        "subject_mag": subject_mag,
        "spatial_motion": spatial_motion,
        "spatial_flow": spatial_flow,
    }


def detect_cut_frames(
    feats: dict,
    cut_sensitivity: float = 0.52,
    min_shot_sec: float = 0.8,
    manual_cut_times: Optional[List[float]] = None,
) -> List[int]:
    """Return sorted interior cut frame indices (excluding 0 and N), catching hard cuts AND multi-frame transitions."""
    n = feats["frame_count"]
    fps = feats["fps"]
    min_gap = max(4, int(round(min_shot_sec * fps)))

    if manual_cut_times is not None:
        cuts = sorted({
            max(1, min(n - 2, int(round(t * fps))))
            for t in manual_cut_times
            if 0.15 < t < (n / fps - 0.15)
        })
        return cuts

    hist_d = feats["hist_diffs"]
    span_hist_d = feats.get("span_hist_diffs", np.zeros(n, dtype=np.float32))
    pix_d = feats["pix_diffs"]
    luma = feats["mean_luma"]
    flow_mag = feats["flow_mag"]

    # Combined single-frame visual discontinuity score (sharp hard cuts)
    combined = 0.65 * hist_d + 0.35 * np.clip(pix_d * 2.5, 0.0, 1.0)

    # Higher sensitivity => lower threshold
    # sensitivity 0.52 -> threshold ~0.34; sensitivity 0.85 -> ~0.18; sensitivity 0.2 -> ~0.52
    base_thresh = float(np.clip(0.62 - cut_sensitivity * 0.52, 0.14, 0.60))

    # Adaptive local baseline to avoid false cuts on steady fast camera motion
    win = max(5, int(round(fps * 0.4)))
    span = max(3, int(round(fps * 0.20)))
    candidate_cuts: List[Tuple[int, float]] = []

    for i in range(min_gap, n - min_gap):
        lo = max(1, i - win)
        hi = min(n, i + win + 1)
        local_med = float(np.median(combined[lo:hi]))
        score = float(combined[i])

        # 1. Catch fade-to-black / occlusion-black valley centers
        is_black_valley = (
            luma[i] < 24.0
            and luma[i] <= float(np.min(luma[max(0, i - 3):min(n, i + 4)]))
            and (float(np.max(luma[max(0, i - win):i])) > 48.0)
            and (float(np.max(luma[i + 1:min(n, i + win + 1)])) > 48.0)
        )

        # 2. Catch multi-frame whip-pan / zoom-burst / dissolve transitions
        span_score = float(span_hist_d[i])
        span_win_lo = max(span, i - win * 2)
        span_win_hi = min(n - span, i + win * 2 + 1)
        span_local_med = float(np.median(span_hist_d[span_win_lo:span_win_hi])) if span_win_hi > span_win_lo else 0.0
        local_flow_peak = float(np.max(flow_mag[max(1, i - 2):min(n, i + 3)]))
        local_flow_med = float(np.median(flow_mag[lo:hi]))
        is_multiframe_transition = (
            span_score >= max(0.28, base_thresh - 0.04)
            and span_score >= span_local_med * 2.2 + 0.10
            and span_score >= float(np.max(span_hist_d[max(span, i - span):min(n - span, i + span + 1)]))
            and (local_flow_peak >= max(2.2, local_flow_med * 1.8) or span_score >= 0.45)
        )

        if is_black_valley:
            candidate_cuts.append((i, 1.2))
        elif score >= base_thresh and score >= local_med * 2.2 + 0.08:
            # Local maximum check within ±3 frames
            if score >= float(np.max(combined[max(1, i - 3):min(n, i + 4)])):
                candidate_cuts.append((i, score))
        elif is_multiframe_transition:
            candidate_cuts.append((i, span_score * 0.65))

    # Greedy NMS by score enforcing min_gap
    selected: List[int] = []
    for idx, _score in sorted(candidate_cuts, key=lambda x: x[1], reverse=True):
        if all(abs(idx - existing) >= min_gap for existing in selected):
            selected.append(idx)

    selected.sort()
    return selected


def analyze_shot_camera(feats: dict, start_idx: int, end_idx: int) -> CameraMetrics:
    # Trim transition boundary frames (~0.2s on both ends) so whip-pan/dissolve tails don't distort interior camera motion
    fps = feats.get("fps", 24.0)
    pad = min(max(2, int(round(fps * 0.20))), max(1, (end_idx - start_idx) // 5))
    lo = min(end_idx - 1, start_idx + pad)
    hi = max(lo + 1, end_idx - pad)

    dx = feats["flow_dx"][lo:hi]
    dy = feats["flow_dy"][lo:hi]
    zoom = feats["flow_zoom"][lo:hi]
    mag = feats["flow_mag"][lo:hi]

    if len(mag) == 0:
        label, prompt = CAMERA_LABELS["static"]
        return CameraMetrics(motion_type="static", motion_label_zh=label, motion_prompt_en=prompt)

    mean_dx = float(np.mean(dx))
    mean_dy = float(np.mean(dy))
    mean_zoom = float(np.mean(zoom))
    mean_mag = float(np.mean(mag))
    peak_mag = float(np.max(mag))

    # High-frequency jitter / handheld shake score
    if len(dx) >= 3:
        ddx = np.diff(dx)
        ddy = np.diff(dy)
        shake = float(np.std(ddx) + np.std(ddy))
    else:
        shake = 0.0

    # Notice: optical flow moves OPPOSITE to camera pan direction!
    # If camera pans right -> scene pixels flow left (dx < 0).
    cam_pan_x = -mean_dx
    cam_tilt_y = -mean_dy

    motion_type: CameraMotionType = "static"
    abs_pan = abs(cam_pan_x)
    abs_tilt = abs(cam_tilt_y)
    abs_zoom = abs(mean_zoom)

    if mean_mag < 0.32 and abs_zoom < 0.10:
        motion_type = "static"
    elif abs_pan > 6.5 and abs_pan > abs_tilt * 1.5:
        motion_type = "whip_pan_right" if cam_pan_x > 0 else "whip_pan_left"
    elif abs_zoom > 0.14 and abs_zoom >= max(abs_pan, abs_tilt) * 0.45:
        motion_type = "push_in" if mean_zoom > 0 else "pull_out"
    elif abs_pan > 0.55 and abs_pan > abs_tilt * 1.4:
        motion_type = "pan_right" if cam_pan_x > 0 else "pan_left"
    elif abs_tilt > 0.55 and abs_tilt > abs_pan * 1.4:
        motion_type = "tilt_down" if cam_tilt_y > 0 else "tilt_up"
    elif shake > 0.55 and mean_mag >= 0.45:
        motion_type = "handheld_follow"
    elif mean_mag >= 0.9:
        motion_type = "dynamic_orbit"
    else:
        motion_type = "handheld_follow"

    label_zh, prompt_en = CAMERA_LABELS[motion_type]

    # Resample motion energy curve to 12 bins for UI visualization & QA
    bins = 12
    if len(mag) >= 2:
        xs_old = np.linspace(0.0, 1.0, len(mag))
        xs_new = np.linspace(0.0, 1.0, bins)
        profile = np.interp(xs_new, xs_old, mag)
        max_p = float(np.max(profile)) or 1.0
        speed_profile = [round(float(v / max_p), 3) for v in profile]
    else:
        speed_profile = [0.0] * bins

    return CameraMetrics(
        motion_type=motion_type,
        motion_label_zh=label_zh,
        motion_prompt_en=prompt_en,
        mean_dx=round(cam_pan_x, 3),
        mean_dy=round(cam_tilt_y, 3),
        mean_zoom=round(mean_zoom, 3),
        mean_magnitude=round(mean_mag, 3),
        peak_magnitude=round(peak_mag, 3),
        shake_score=round(shake, 3),
        speed_profile=speed_profile,
    )


def classify_boundary_transition(feats: dict, cut_idx: int) -> TransitionInfo:
    n = feats["frame_count"]
    fps = feats["fps"]
    half_win = max(3, int(round(fps * 0.25)))
    lo = max(1, cut_idx - half_win)
    hi = min(n - 1, cut_idx + half_win + 1)

    luma_win = feats["mean_luma"][lo:hi]
    dx_win = feats["flow_dx"][lo:hi]
    dy_win = feats["flow_dy"][lo:hi]
    zoom_win = feats["flow_zoom"][lo:hi]
    mag_win = feats["flow_mag"][lo:hi]
    hist_win = feats["hist_diffs"][lo:hi]

    min_luma = float(np.min(luma_win)) if len(luma_win) else 128.0
    max_luma = float(np.max(luma_win)) if len(luma_win) else 128.0
    # Compute interior baseline luminance outside immediate boundary
    base_luma = float(np.median(feats["mean_luma"][max(0, cut_idx - 2 * half_win):min(n, cut_idx + 2 * half_win)]))

    # Exclude exact cut frame itself (which has invalid cross-shot flow) when measuring approach/exit burst
    pre_slice = slice(max(1, cut_idx - half_win), max(2, cut_idx))
    post_slice = slice(min(n - 1, cut_idx + 1), min(n, cut_idx + half_win + 1))
    adj_dx = np.concatenate([feats["flow_dx"][pre_slice], feats["flow_dx"][post_slice]])
    adj_dy = np.concatenate([feats["flow_dy"][pre_slice], feats["flow_dy"][post_slice]])
    adj_zoom = np.concatenate([feats["flow_zoom"][pre_slice], feats["flow_zoom"][post_slice]])
    adj_mag = np.concatenate([feats["flow_mag"][pre_slice], feats["flow_mag"][post_slice]])

    peak_dx = float(adj_dx[np.argmax(np.abs(adj_dx))]) if len(adj_dx) else 0.0
    peak_dy = float(adj_dy[np.argmax(np.abs(adj_dy))]) if len(adj_dy) else 0.0
    peak_zoom = float(adj_zoom[np.argmax(np.abs(adj_zoom))]) if len(adj_zoom) else 0.0
    peak_mag = float(np.max(adj_mag)) if len(adj_mag) else 0.0

    t_type: TransitionType = "hard_cut"
    dur_ms = 0
    conf = 0.82

    if min_luma < 26.0 and (base_luma - min_luma) > 25.0:
        t_type = "fade_black"
        dark_frames = int(np.sum(luma_win < 42.0))
        dur_ms = int(np.clip(round((dark_frames / fps) * 1000) + 120, 200, 650))
        conf = 0.92
    elif max_luma > 235.0 and (max_luma - base_luma) > 45.0:
        t_type = "flash_white"
        dur_ms = 240
        conf = 0.88
    elif abs(peak_dx) > 4.2 and abs(peak_dx) > abs(peak_dy) * 1.4:
        # Optical flow opposite to camera pan
        t_type = "whip_pan_right" if (-peak_dx) > 0 else "whip_pan_left"
        dur_ms = 240
        conf = 0.86
    elif abs(peak_dy) > 4.2 and abs(peak_dy) > abs(peak_dx) * 1.4:
        t_type = "whip_pan_down" if (-peak_dy) > 0 else "whip_pan_up"
        dur_ms = 240
        conf = 0.84
    elif abs(peak_zoom) > 1.35:
        t_type = "zoom_in_burst" if peak_zoom > 0 else "zoom_out_burst"
        dur_ms = 260
        conf = 0.82
    else:
        # Check if multiple consecutive frames have moderate hist_diffs (dissolve)
        moderate = int(np.sum(hist_win > 0.06))
        peak_hist = float(np.max(hist_win)) if len(hist_win) else 0.0
        if moderate >= 5 and peak_hist < 0.42:
            t_type = "cross_dissolve"
            dur_ms = 350
            conf = 0.76
        else:
            t_type = "hard_cut"
            dur_ms = 0
            conf = 0.90

    return TransitionInfo(
        transition_type=t_type,
        label_zh=TRANSITION_LABELS[t_type],
        duration_ms=dur_ms,
        confidence=round(conf, 2),
        flow_spike=round(peak_mag, 2),
        luminance_dip=round(max(0.0, base_luma - min_luma), 1),
    )


def _save_frame_at_index(cap: cv2.VideoCapture, frame_idx: int, out_path: Path) -> None:
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, frame_idx))
    ok, frame = cap.read()
    if ok and frame is not None:
        cv2.imwrite(str(out_path), frame)


def analyze_video_step1(
    video_path: Path,
    project_dir: Path,
    cut_sensitivity: float = 0.52,
    min_shot_sec: float = 0.8,
    manual_cut_times: Optional[List[float]] = None,
) -> Tuple[VideoMeta, List[ShotInfo]]:
    """Run full Step 1: probe, audio extract, cut detection, camera/transition analysis, shot split & keyframes."""
    meta = probe_video(video_path)
    if meta.has_audio:
        meta.audio_path = extract_audio(video_path, project_dir)

    feats = _compute_frame_features(video_path)
    fps = feats["fps"]
    total_frames = feats["frame_count"]

    cuts = detect_cut_frames(
        feats,
        cut_sensitivity=cut_sensitivity,
        min_shot_sec=min_shot_sec,
        manual_cut_times=manual_cut_times,
    )

    boundaries = [0] + cuts + [total_frames]
    shots_dir = project_dir / "shots"
    kf_dir = project_dir / "keyframes"
    shots_dir.mkdir(parents=True, exist_ok=True)
    kf_dir.mkdir(parents=True, exist_ok=True)

    # Clear old shot clips & keyframes before regenerating
    for p in list(shots_dir.glob("*.mp4")) + list(kf_dir.glob("*.png")):
        p.unlink(missing_ok=True)

    cap = cv2.VideoCapture(str(video_path))
    shots: List[ShotInfo] = []

    for idx in range(len(boundaries) - 1):
        s_frame = boundaries[idx]
        e_frame = boundaries[idx + 1]
        shot_num = idx + 1
        shot_id = f"shot_{shot_num:02d}"

        start_sec = round(s_frame / fps, 3)
        end_sec = round(e_frame / fps, 3)
        duration_sec = round(max(0.1, end_sec - start_sec), 3)

        camera = analyze_shot_camera(feats, s_frame, e_frame)
        transition_out = (
            classify_boundary_transition(feats, e_frame)
            if idx < len(boundaries) - 2
            else None
        )

        # Split exact clip using FFmpeg
        clip_rel = f"shots/{shot_id}.mp4"
        clip_abs = project_dir / clip_rel
        run_cmd([
            "ffmpeg", "-y",
            "-ss", f"{start_sec:.3f}",
            "-i", str(video_path),
            "-t", f"{duration_sec:.3f}",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            str(clip_abs),
        ])

        # Also build a Flow-ready 1:1 Video-Edit input clip:
        # Exact integer duration (3-15s) matching Google Flow's duration dropdown via tail-frame freeze padding,
        # 24fps, max-720p short edge, audio stripped (-an) so Omni 1.2 Flash never stretches or re-times actions!
        flow_int_dur = int(max(3, min(15, math.ceil(duration_sec))))
        pad_tail_sec = round(max(0.0, flow_int_dur - duration_sec), 3)
        flow_in_rel = f"shots/{shot_id}_flow_input.mp4"
        flow_in_abs = project_dir / flow_in_rel
        vf_parts = ["fps=24"]
        if min(meta.width, meta.height) > 720:
            if meta.height >= meta.width:
                vf_parts.append("scale=720:-2")
            else:
                vf_parts.append("scale=-2:720")
        if pad_tail_sec > 0.02:
            vf_parts.append(f"tpad=stop_mode=clone:stop_duration={pad_tail_sec + 0.15:.3f}")
        run_cmd([
            "ffmpeg", "-y",
            "-i", str(clip_abs),
            "-vf", ",".join(vf_parts),
            "-t", f"{flow_int_dur}.000",
            "-an",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(flow_in_abs),
        ])

        # Extract clean keyframes (slightly inset from transition boundaries to avoid motion blur)
        inset = min(3, max(0, (e_frame - s_frame) // 6))
        kf_start_idx = min(total_frames - 1, s_frame + inset)
        kf_mid_idx = min(total_frames - 1, (s_frame + e_frame) // 2)
        kf_end_idx = max(kf_start_idx, min(total_frames - 1, e_frame - 1 - inset))

        start_kf_rel = f"keyframes/{shot_id}_start.png"
        mid_kf_rel = f"keyframes/{shot_id}_mid.png"
        end_kf_rel = f"keyframes/{shot_id}_end.png"

        _save_frame_at_index(cap, kf_start_idx, project_dir / start_kf_rel)
        _save_frame_at_index(cap, kf_mid_idx, project_dir / mid_kf_rel)
        _save_frame_at_index(cap, kf_end_idx, project_dir / end_kf_rel)

        shots.append(
            ShotInfo(
                index=shot_num,
                shot_id=shot_id,
                start_sec=start_sec,
                end_sec=end_sec,
                duration_sec=duration_sec,
                start_frame_idx=s_frame,
                end_frame_idx=e_frame,
                clip_path=clip_rel,
                flow_input_clip_path=flow_in_rel,
                flow_input_duration_sec=flow_int_dur,
                flow_pad_tail_sec=pad_tail_sec,
                start_frame_path=start_kf_rel,
                mid_frame_path=mid_kf_rel,
                end_frame_path=end_kf_rel,
                camera=camera,
                transition_out=transition_out,
            )
        )

    cap.release()
    return meta, shots

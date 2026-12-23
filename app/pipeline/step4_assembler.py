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
from .step1_analyzer import _compute_frame_features, run_cmd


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


def _compute_frames_flow_matrix(frames: List[np.ndarray], target_width: int = 160) -> Tuple[np.ndarray, np.ndarray, int]:
    """
    Compute per-frame:
      - `cam_mat` (N, 4): true background camera flow `(dx, dy, zoom, mag)` using textured perimeter pixels
      - `spatial_flow` (N, 27): 3x3 signed directional residual body-motion grid `(fx_res, fy_res, mag_res)`
    """
    n = len(frames)
    if n < 2:
        return np.zeros((max(1, n), 4), dtype=np.float32), np.zeros((max(1, n), 27), dtype=np.float32), target_width

    h0, w0 = frames[0].shape[:2]
    scale = target_width / float(w0)
    new_h = max(32, int(round(h0 * scale)))
    grays = [
        cv2.cvtColor(cv2.resize(fr, (target_width, new_h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        for fr in frames
    ]

    yy, xx = np.mgrid[0:new_h, 0:target_width].astype(np.float32)
    rx = xx - (target_width * 0.5)
    ry = yy - (new_h * 0.5)
    rnorm = np.sqrt(rx * rx + ry * ry) + 1e-5
    ux = rx / rnorm
    uy = ry / rnorm
    ring_mask = rnorm > (min(target_width, new_h) * 0.24)
    bg_mask = ~(
        (xx >= target_width * 0.22) & (xx <= target_width * 0.78)
        & (yy >= new_h * 0.14) & (yy <= new_h * 0.94)
    )
    y_edges = [0, new_h // 3, (2 * new_h) // 3, new_h]
    x_edges = [0, target_width // 3, (2 * target_width) // 3, target_width]

    cam_mat = np.zeros((n, 4), dtype=np.float32)
    spatial_flow = np.zeros((n, 27), dtype=np.float32)
    for i in range(1, n):
        flow = cv2.calcOpticalFlowFarneback(
            grays[i - 1], grays[i], None,
            pyr_scale=0.5, levels=3, winsize=13, iterations=2, poly_n=5, poly_sigma=1.1, flags=0,
        )
        fx, fy = flow[..., 0], flow[..., 1]
        mag = np.sqrt(fx * fx + fy * fy)

        gx = cv2.Sobel(grays[i - 1], cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(grays[i - 1], cv2.CV_32F, 0, 1, ksize=3)
        textured = (gx * gx + gy * gy) > (18.0 * 18.0)

        bg_tex = bg_mask & textured
        if int(np.sum(bg_tex)) >= 30:
            cam_mask = bg_tex
        elif int(np.sum(textured)) >= 30:
            cam_mask = textured
        else:
            cam_mask = np.ones_like(textured, dtype=bool)

        dx_v = float(np.median(fx[cam_mask]))
        dy_v = float(np.median(fy[cam_mask]))
        mag_v = float(np.median(mag[cam_mask]))

        fx_res = fx - dx_v
        fy_res = fy - dy_v
        radial = fx_res * ux + fy_res * uy
        zmask = ring_mask & cam_mask
        if int(np.sum(zmask)) >= 25:
            z_v = float(np.median(radial[zmask]))
        elif np.any(ring_mask & textured):
            z_v = float(np.median(radial[ring_mask & textured]))
        elif np.any(ring_mask):
            z_v = float(np.median(radial[ring_mask]))
        else:
            z_v = 0.0
        cam_mat[i] = (dx_v, dy_v, z_v, mag_v)

        res_mag_full = np.sqrt(fx_res * fx_res + fy_res * fy_res)
        cell_idx = 0
        for r in range(3):
            for c in range(3):
                ys = slice(y_edges[r], y_edges[r + 1])
                xs = slice(x_edges[c], x_edges[c + 1])
                if fx_res[ys, xs].size:
                    base = cell_idx * 3
                    spatial_flow[i, base] = float(np.mean(fx_res[ys, xs]))
                    spatial_flow[i, base + 1] = float(np.mean(fy_res[ys, xs]))
                    spatial_flow[i, base + 2] = float(np.mean(res_mag_full[ys, xs]))
                cell_idx += 1
    return cam_mat, spatial_flow, target_width


def _compute_dtw_frame_map(orig_mat: np.ndarray, gen_mat: np.ndarray) -> np.ndarray:
    """
    Sakoe-Chiba banded Monotonic DTW mapping each original frame index `i in [0, N-1]`
    to its optimal fractional generated frame index `j in [0, M-1]` so gestures, steps,
    and camera speed bursts hit on the exact original millisecond.
    """
    n = len(orig_mat)
    m = len(gen_mat)
    if n < 3 or m < 3:
        return np.linspace(0.0, max(0, m - 1), n, dtype=np.float32)

    # Normalize features gently (floor std so flat static shots don't amplify sensor noise).
    # Supports 4-ch camera flow, 13-ch magnitude spatial flow, and 31-ch signed directional spatial flow!
    def _norm(mat: np.ndarray) -> np.ndarray:
        d = mat.shape[1]
        if d == 31:
            # 4 camera channels + 9x3 signed (fx_res, fy_res, mag_res) cells; center body weighted slightly higher
            cam_w = [1.2, 1.2, 2.5, 1.0]
            cell_scales = [0.65, 0.75, 0.65, 0.80, 1.00, 0.80, 0.70, 0.80, 0.70]
            sp_w: List[float] = []
            for cs in cell_scales:
                sp_w.extend([cs * 0.90, cs * 0.90, cs * 0.70])
            w = np.array(cam_w + sp_w, dtype=np.float32)
        elif d == 13:
            w = np.array([1.0, 1.0, 2.5, 1.0, 0.75, 0.75, 0.75, 0.85, 0.95, 0.85, 0.75, 0.75, 0.75], dtype=np.float32)
        else:
            w = np.array([1.0, 1.0, 2.5, 1.2], dtype=np.float32)[:d]
        weighted = mat * w
        mean = np.mean(weighted, axis=0, keepdims=True)
        std = np.std(weighted, axis=0, keepdims=True) + 0.25
        return (weighted - mean) / std

    A = _norm(orig_mat)
    B = _norm(gen_mat)

    band = max(4, int(round(max(n, m) * 0.22)))
    INF = 1e9
    dp = np.full((n, m), INF, dtype=np.float32)
    back = np.zeros((n, m), dtype=np.int8)  # 0=diag, 1=up(i-1,j), 2=left(i,j-1)

    dp[0, 0] = float(np.linalg.norm(A[0] - B[0]))
    for i in range(n):
        center_j = int(round((i / float(max(1, n - 1))) * (m - 1)))
        j_lo = max(0, center_j - band)
        j_hi = min(m, center_j + band + 1)
        for j in range(j_lo, j_hi):
            if i == 0 and j == 0:
                continue
            # Light diagonal progress prior prevents unnatural freezes or skips
            prog_pen = 0.14 * abs((i / float(max(1, n - 1))) - (j / float(max(1, m - 1))))
            cost = float(np.linalg.norm(A[i] - B[j])) + prog_pen
            best_prev = INF
            best_dir = 0
            if i > 0 and j > 0 and dp[i - 1, j - 1] < best_prev:
                best_prev = dp[i - 1, j - 1]
                best_dir = 0
            if i > 0 and dp[i - 1, j] + 0.18 < best_prev:
                best_prev = dp[i - 1, j] + 0.18
                best_dir = 1
            if j > 0 and dp[i, j - 1] + 0.18 < best_prev:
                best_prev = dp[i, j - 1] + 0.18
                best_dir = 2
            dp[i, j] = cost + best_prev
            back[i, j] = best_dir

    # Backtrack optimal path and aggregate average j per original frame i
    path_i: List[int] = []
    path_j: List[int] = []
    i, j = n - 1, m - 1
    while i > 0 or j > 0:
        path_i.append(i)
        path_j.append(j)
        d = int(back[i, j])
        if d == 0 and i > 0 and j > 0:
            i -= 1
            j -= 1
        elif d == 1 and i > 0:
            i -= 1
        elif j > 0:
            j -= 1
        else:
            break
    path_i.append(0)
    path_j.append(0)

    sums = np.zeros(n, dtype=np.float32)
    counts = np.zeros(n, dtype=np.float32)
    for pi, pj in zip(path_i, path_j):
        sums[pi] += pj
        counts[pi] += 1.0
    raw_map = np.where(counts > 0, sums / np.maximum(counts, 1.0), np.linspace(0, m - 1, n))

    # Smooth the warp curve (5-frame kernel) & enforce strict monotonicity so motion stays silky smooth
    if n >= 5:
        ker = np.array([0.1, 0.2, 0.4, 0.2, 0.1], dtype=np.float32)
        padded = np.pad(raw_map, (2, 2), mode="edge")
        smoothed = np.convolve(padded, ker, mode="valid")
    else:
        smoothed = raw_map
    smoothed[0] = 0.0
    smoothed[-1] = float(m - 1)
    smoothed = np.maximum.accumulate(np.clip(smoothed, 0.0, float(m - 1)))
    return smoothed.astype(np.float32)


def _resample_frames_by_indices(raw: List[np.ndarray], indices: np.ndarray) -> List[np.ndarray]:
    src_n = len(raw)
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
            aligned.append(cv2.addWeighted(raw[i0], 1.0 - alpha, raw[i1], alpha, 0.0))
    return aligned


def _lock_camera_trajectory_frames(
    orig_mat: np.ndarray,
    aligned_frames: List[np.ndarray],
    feat_w: int = 160,
) -> List[np.ndarray]:
    """
    Apply a smooth, bounded (±5% overscan) affine residual camera correction so the generated clip's
    global camera pan/tilt/push-in curve matches the original shot 1:1 with zero black borders.
    """
    n = len(aligned_frames)
    if n < 4 or len(orig_mat) < 4:
        return aligned_frames

    gen_mat, _gen_sp, gw = _compute_frames_flow_matrix(aligned_frames, target_width=feat_w)
    # Resample original optical flow matrix to exact length n
    xs_old = np.linspace(0.0, 1.0, len(orig_mat))
    xs_new = np.linspace(0.0, 1.0, n)
    orig_dx = np.interp(xs_new, xs_old, orig_mat[:, 0]) / float(feat_w)
    orig_dy = np.interp(xs_new, xs_old, orig_mat[:, 1]) / float(feat_w)
    orig_zm = np.interp(xs_new, xs_old, orig_mat[:, 2]) / float(feat_w)

    gen_dx = gen_mat[:, 0] / float(gw)
    gen_dy = gen_mat[:, 1] / float(gw)
    gen_zm = gen_mat[:, 2] / float(gw)

    # If both original and generated background cameras are genuinely static tripod shots,
    # skip affine warping completely so we NEVER introduce unnecessary overscan zoom or crop boots/headroom!
    orig_cam_rms = float(np.sqrt(np.mean(orig_dx ** 2 + orig_dy ** 2 + orig_zm ** 2)))
    gen_cam_rms = float(np.sqrt(np.mean(gen_dx ** 2 + gen_dy ** 2 + gen_zm ** 2)))
    if orig_cam_rms < 0.0020 and gen_cam_rms < 0.0025:
        return aligned_frames

    # Residual image-space shift needed to match original optical flow
    err_dx = orig_dx - gen_dx
    err_dy = orig_dy - gen_dy
    err_zm = orig_zm - gen_zm

    rms_err = float(np.sqrt(np.mean(err_dx ** 2 + err_dy ** 2 + err_zm ** 2)))
    if rms_err < 0.0022:
        # Already tightly locked — skip resampling to preserve maximum native sharpness & full framing
        return aligned_frames

    # Leaky integration keeps camera path accurate without unbounded random-walk drift
    cum_tx = np.zeros(n, dtype=np.float32)
    cum_ty = np.zeros(n, dtype=np.float32)
    cum_zm = np.zeros(n, dtype=np.float32)
    for i in range(1, n):
        cum_tx[i] = cum_tx[i - 1] * 0.94 + float(err_dx[i])
        cum_ty[i] = cum_ty[i - 1] * 0.94 + float(err_dy[i])
        cum_zm[i] = cum_zm[i - 1] * 0.94 + float(err_zm[i])

    # Remove DC offset & smooth gently (5-frame window)
    if n >= 5:
        ker = np.array([0.1, 0.2, 0.4, 0.2, 0.1], dtype=np.float32)
        cum_tx = np.convolve(np.pad(cum_tx, (2, 2), mode="edge"), ker, mode="valid")
        cum_ty = np.convolve(np.pad(cum_ty, (2, 2), mode="edge"), ker, mode="valid")
        cum_zm = np.convolve(np.pad(cum_zm, (2, 2), mode="edge"), ker, mode="valid")

    cum_tx = np.clip(cum_tx - float(np.mean(cum_tx)), -0.035, 0.035)
    cum_ty = np.clip(cum_ty - float(np.mean(cum_ty)), -0.035, 0.035)
    cum_zm = np.clip(cum_zm - float(np.min(cum_zm)), 0.0, 0.06)

    max_shift = float(max(np.max(np.abs(cum_tx)), np.max(np.abs(cum_ty))))
    base_overscan = 1.0 + max_shift * 2.15  # guarantees zero black borders

    h, w = aligned_frames[0].shape[:2]
    cx, cy = w * 0.5, h * 0.5
    locked: List[np.ndarray] = []
    for i, fr in enumerate(aligned_frames):
        sc = float(base_overscan + cum_zm[i])
        tx_px = float(cum_tx[i] * w)
        ty_px = float(cum_ty[i] * h)
        M = np.array(
            [
                [sc, 0.0, (1.0 - sc) * cx + tx_px],
                [0.0, sc, (1.0 - sc) * cy + ty_px],
            ],
            dtype=np.float32,
        )
        warped = cv2.warpAffine(fr, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
        locked.append(warped)
    return locked


def _load_aligned_frames(
    video_path: Path,
    target_frames: int,
    target_w: int,
    target_h: int,
    timing_mode: str = "motion_dtw",
    orig_clip_path: Optional[Path] = None,
    orig_duration_sec: Optional[float] = None,
    flow_input_duration_sec: int = 0,
    flow_pad_tail_sec: float = 0.0,
    lock_camera_trajectory: bool = False,
) -> List[np.ndarray]:
    """Read clip, auto-strip Flow freeze-padding tail, align to `target_frames`, and optionally lock camera trajectory."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open clip: {video_path}")

    gen_fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    raw: List[np.ndarray] = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        raw.append(_cover_resize(frame, target_w, target_h))
    cap.release()

    if not raw:
        raise RuntimeError(f"Clip contains 0 readable frames: {video_path}")

    # Auto-strip tail freeze padding if this clip came back from Google Flow's exact-integer flow_input.mp4
    gen_dur = len(raw) / float(gen_fps)
    if (
        orig_clip_path is not None
        and video_path.resolve() != orig_clip_path.resolve()
        and flow_pad_tail_sec > 0.05
        and flow_input_duration_sec > 0
        and orig_duration_sec
        and abs(gen_dur - float(flow_input_duration_sec)) <= 0.30
    ):
        keep_ratio = max(0.25, min(1.0, float(orig_duration_sec) / float(flow_input_duration_sec)))
        keep_n = max(2, int(round(len(raw) * keep_ratio)))
        raw = raw[:keep_n]

    target_frames = max(2, target_frames)
    src_n = len(raw)

    if timing_mode == "trim_pad":
        if src_n >= target_frames:
            aligned = raw[:target_frames]
        else:
            aligned = raw + [raw[-1].copy() for _ in range(target_frames - src_n)]
        return aligned

    orig_mat: Optional[np.ndarray] = None
    has_distinct_orig = (
        orig_clip_path is not None
        and orig_clip_path.exists()
        and video_path.resolve() != orig_clip_path.resolve()
    )

    if timing_mode == "motion_dtw" and has_distinct_orig:
        orig_feats = _compute_frame_features(orig_clip_path, target_width=160)
        orig_mat = np.stack(
            [orig_feats["flow_dx"], orig_feats["flow_dy"], orig_feats["flow_zoom"], orig_feats["flow_mag"]],
            axis=1,
        )
        orig_dtw_feat = np.concatenate([orig_mat, orig_feats["spatial_flow"]], axis=1)
        gen_mat, gen_sp, _ = _compute_frames_flow_matrix(raw, target_width=160)
        gen_dtw_feat = np.concatenate([gen_mat, gen_sp], axis=1)
        dtw_map = _compute_dtw_frame_map(orig_dtw_feat, gen_dtw_feat)
        # Resample DTW map from len(orig_mat) -> exact target_frames
        xs_old = np.linspace(0.0, 1.0, len(dtw_map))
        xs_new = np.linspace(0.0, 1.0, target_frames)
        indices = np.interp(xs_new, xs_old, dtw_map)
        aligned = _resample_frames_by_indices(raw, indices)
    else:
        # Linear smooth speed_match across exact frame budget
        indices = np.linspace(0, src_n - 1, target_frames)
        aligned = _resample_frames_by_indices(raw, indices)

    if lock_camera_trajectory and has_distinct_orig:
        if orig_mat is None:
            orig_feats = _compute_frame_features(orig_clip_path, target_width=160)
            orig_mat = np.stack(
                [orig_feats["flow_dx"], orig_feats["flow_dy"], orig_feats["flow_zoom"], orig_feats["flow_mag"]],
                axis=1,
            )
        aligned = _lock_camera_trajectory_frames(orig_mat, aligned, feat_w=160)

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
        orig_a_tail = [frames_a[a_tail_start + k].copy() for k in range(half_n)]
        orig_b_head = [frames_b[k].copy() for k in range(half_n)]
        for k in range(half_n):
            # Symmetrical dissolve centered on cut boundary, zero duration loss & no double-blending
            alpha_a = 0.5 * ((k + 1) / float(half_n))
            frames_a[a_tail_start + k] = cv2.addWeighted(
                orig_a_tail[k], 1.0 - alpha_a, orig_b_head[k], alpha_a, 0.0
            )
            alpha_b = 0.5 * ((half_n - k) / float(half_n))
            frames_b[k] = cv2.addWeighted(
                orig_b_head[k], 1.0 - alpha_b, orig_a_tail[k], alpha_b, 0.0
            )

    elif t_type in ("whip_pan_left", "whip_pan_right", "whip_pan_up", "whip_pan_down"):
        axis = "horizontal" if t_type in ("whip_pan_left", "whip_pan_right") else "vertical"
        sign = -1.0 if t_type in ("whip_pan_right", "whip_pan_down") else 1.0
        max_blur = max(15, int((w if axis == "horizontal" else h) * 0.075))
        # Snapshot clean boundary frames before modifying frames_a in place
        orig_a_last = frames_a[-1].copy()
        orig_b_first = frames_b[0].copy()

        def _feathered_swipe(src_main: np.ndarray, src_peek: np.ndarray, shift_px: int, blur_k: int, incoming: bool) -> np.ndarray:
            canvas = np.zeros_like(src_main)
            if axis == "horizontal":
                seam = (w - shift_px) if ((sign < 0 and not incoming) or (sign > 0 and incoming)) else shift_px
                if (sign < 0 and not incoming) or (sign > 0 and incoming):
                    canvas[:, :w - shift_px] = src_main[:, shift_px:]
                    if shift_px > 0:
                        canvas[:, w - shift_px:] = src_peek[:, :shift_px]
                else:
                    canvas[:, shift_px:] = src_main[:, :w - shift_px]
                    if shift_px > 0:
                        canvas[:, :shift_px] = src_peek[:, w - shift_px:]
                # Softly feather ±8% across the seam so no hard vertical line appears during swipe
                feather = max(10, int(w * 0.08))
                lo_x = max(0, seam - feather)
                hi_x = min(w, seam + feather)
                if hi_x > lo_x + 2 and shift_px > 0:
                    band_w = hi_x - lo_x
                    alpha = np.linspace(0.0, 1.0, band_w, dtype=np.float32)[None, :, None]
                    left_sample = canvas[:, max(0, lo_x - 1):max(1, lo_x)].astype(np.float32)
                    right_sample = canvas[:, min(w - 1, hi_x):min(w, hi_x + 1)].astype(np.float32)
                    grad = left_sample * (1.0 - alpha) + right_sample * alpha
                    canvas[:, lo_x:hi_x] = np.clip(0.55 * canvas[:, lo_x:hi_x].astype(np.float32) + 0.45 * grad, 0, 255).astype(np.uint8)
            else:
                seam = (h - shift_px) if ((sign < 0 and not incoming) or (sign > 0 and incoming)) else shift_px
                if (sign < 0 and not incoming) or (sign > 0 and incoming):
                    canvas[:h - shift_px, :] = src_main[shift_px:, :]
                    if shift_px > 0:
                        canvas[h - shift_px:, :] = src_peek[:shift_px, :]
                else:
                    canvas[shift_px:, :] = src_main[:h - shift_px, :]
                    if shift_px > 0:
                        canvas[:shift_px, :] = src_peek[h - shift_px:, :]
                feather = max(10, int(h * 0.08))
                lo_y = max(0, seam - feather)
                hi_y = min(h, seam + feather)
                if hi_y > lo_y + 2 and shift_px > 0:
                    band_h = hi_y - lo_y
                    alpha = np.linspace(0.0, 1.0, band_h, dtype=np.float32)[:, None, None]
                    top_sample = canvas[max(0, lo_y - 1):max(1, lo_y), :].astype(np.float32)
                    bot_sample = canvas[min(h - 1, hi_y):min(h, hi_y + 1), :].astype(np.float32)
                    grad = top_sample * (1.0 - alpha) + bot_sample * alpha
                    canvas[lo_y:hi_y, :] = np.clip(0.55 * canvas[lo_y:hi_y, :].astype(np.float32) + 0.45 * grad, 0, 255).astype(np.uint8)
            return _directional_motion_blur(canvas, blur_k, axis=axis)

        for k in range(half_n):
            p = ((k + 1) / float(half_n)) ** 1.6
            blur_k = max(5, int(max_blur * p))
            shift = int(round((w if axis == "horizontal" else h) * 0.5 * p))
            frames_a[a_tail_start + k] = _feathered_swipe(frames_a[a_tail_start + k], orig_b_first, shift, blur_k, incoming=False)

        for k in range(half_n):
            p = ((half_n - k) / float(half_n)) ** 1.6
            blur_k = max(5, int(max_blur * p))
            shift = int(round((w if axis == "horizontal" else h) * 0.5 * p))
            frames_b[k] = _feathered_swipe(frames_b[k], orig_a_last, shift, blur_k, incoming=True)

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
        orig_abs = (project_dir / shot.clip_path) if (shot.clip_path and (project_dir / shot.clip_path).exists()) else None
        frames = _load_aligned_frames(
            project_dir / clip_rel,
            target_frames=n_frames,
            target_w=target_w,
            target_h=target_h,
            timing_mode=cfg.timing_mode,
            orig_clip_path=orig_abs,
            orig_duration_sec=shot.duration_sec,
            flow_input_duration_sec=shot.flow_input_duration_sec,
            flow_pad_tail_sec=shot.flow_pad_tail_sec,
            lock_camera_trajectory=cfg.lock_camera_trajectory,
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

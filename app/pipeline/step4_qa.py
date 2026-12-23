from __future__ import annotations

"""
Step 4A: Automatic Quality Assurance (QA) for Replicated Shots.

Measures:
  1. Camera Motion Fidelity (0-100): Compares dense optical flow trajectories (pan X, tilt Y, zoom)
     between original shot and Google Flow generated clip.
  2. Visual Anchor Consistency (0-100): Compares generated clip's opening & mid frames against
     the edited keyframe anchor (or garment reference) in HSV space.
  3. Duration Alignment check.
  4. Pluggable `VLMQualityHook` for future Qwen3-VL / Gemini Vision garment & logo semantic checking.
"""

from pathlib import Path
from typing import List, Optional

import cv2
import numpy as np

from ..models import ProjectData, QAMetrics, ShotInfo
from .step1_analyzer import _compute_frame_features, probe_video


def _resample_1d(arr: np.ndarray, bins: int = 16) -> np.ndarray:
    if len(arr) == 0:
        return np.zeros(bins, dtype=np.float32)
    if len(arr) == 1:
        return np.full(bins, float(arr[0]), dtype=np.float32)
    xs_old = np.linspace(0.0, 1.0, len(arr))
    xs_new = np.linspace(0.0, 1.0, bins)
    return np.interp(xs_new, xs_old, arr).astype(np.float32)


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-4 and nb < 1e-4:
        return 1.0  # Both static!
    if na < 1e-4 or nb < 1e-4:
        return 0.35  # One static, one moving
    return float(np.clip(np.dot(a, b) / (na * nb), -1.0, 1.0))


def _image_hsv_similarity(img_a: np.ndarray, img_b: np.ndarray, center_crop: bool = False) -> float:
    if center_crop:
        ha, wa = img_a.shape[:2]
        hb, wb = img_b.shape[:2]
        img_a = img_a[int(ha * 0.15):int(ha * 0.90), int(wa * 0.20):int(wa * 0.80)]
        img_b = img_b[int(hb * 0.15):int(hb * 0.90), int(wb * 0.20):int(wb * 0.80)]
    a = cv2.resize(img_a, (224, 224), interpolation=cv2.INTER_AREA)
    b = cv2.resize(img_b, (224, 224), interpolation=cv2.INTER_AREA)
    ha = cv2.calcHist([cv2.cvtColor(a, cv2.COLOR_BGR2HSV)], [0, 1], None, [24, 16], [0, 180, 0, 256])
    hb = cv2.calcHist([cv2.cvtColor(b, cv2.COLOR_BGR2HSV)], [0, 1], None, [24, 16], [0, 180, 0, 256])
    cv2.normalize(ha, ha, 0, 1, cv2.NORM_MINMAX)
    cv2.normalize(hb, hb, 0, 1, cv2.NORM_MINMAX)
    corr = float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL))
    return float(np.clip((corr + 1.0) * 50.0, 0.0, 100.0))


def evaluate_shot_qa(
    project: ProjectData,
    shot: ShotInfo,
    project_dir: Path,
    vlm_hook=None,
) -> QAMetrics:
    """Run automated optical-flow camera fidelity and visual anchor consistency QA."""
    if not shot.generated_clip_path:
        return QAMetrics(checked=False, issues=["尚未上传该镜头的 Google Flow 生成片段"])

    gen_abs = project_dir / shot.generated_clip_path
    orig_abs = project_dir / shot.clip_path if shot.clip_path else None
    if not gen_abs.exists():
        return QAMetrics(checked=False, issues=["生成视频文件不存在"])

    gen_meta = probe_video(gen_abs)
    issues: List[str] = []

    # 1. Optical flow camera trajectory fidelity + millisecond timing offset detection
    cam_score = 80.0
    energy_ratio = 1.0
    timing_offset_ms = 0.0
    if orig_abs and orig_abs.exists():
        orig_f = _compute_frame_features(orig_abs, target_width=192)
        gen_f = _compute_frame_features(gen_abs, target_width=192)

        # If generated clip came from our exact-integer tail-padded Flow input, exclude padded freeze tail from QA
        gen_n = len(gen_f["flow_dx"])
        if (
            shot.flow_pad_tail_sec > 0.05
            and shot.flow_input_duration_sec > 0
            and abs(gen_meta.duration_sec - float(shot.flow_input_duration_sec)) <= 0.30
        ):
            keep_ratio = max(0.25, min(1.0, float(shot.duration_sec) / float(shot.flow_input_duration_sec)))
            gen_n = max(3, int(round(gen_n * keep_ratio)))

        g_dx = gen_f["flow_dx"][1:gen_n]
        g_dy = gen_f["flow_dy"][1:gen_n]
        g_zm = gen_f["flow_zoom"][1:gen_n]
        g_mag = gen_f["flow_mag"][1:gen_n]
        g_sub = gen_f["subject_mag"][1:gen_n]
        g_sp = gen_f["spatial_motion"][1:gen_n]
        g_sf = gen_f["spatial_flow"][1:gen_n]

        o_dx = orig_f["flow_dx"][1:]
        o_dy = orig_f["flow_dy"][1:]
        o_zm = orig_f["flow_zoom"][1:]
        o_mag = orig_f["flow_mag"][1:]
        o_sub = orig_f["subject_mag"][1:]
        o_sp = orig_f["spatial_motion"][1:]
        o_sf = orig_f["spatial_flow"][1:]

        orig_vec = np.concatenate([
            _resample_1d(o_dx, 16),
            _resample_1d(o_dy, 16),
            _resample_1d(o_zm * 2.5, 16),
        ])
        gen_vec = np.concatenate([
            _resample_1d(g_dx, 16),
            _resample_1d(g_dy, 16),
            _resample_1d(g_zm * 2.5, 16),
        ])

        orig_cam_mag = float(np.mean(o_mag)) if len(o_mag) else 0.0
        gen_cam_mag = float(np.mean(g_mag)) if len(g_mag) else 0.0
        orig_sub_mag = float(np.mean(o_sub)) + 1e-4
        gen_sub_mag = float(np.mean(g_sub)) + 1e-4

        # Signed directional 3x3 spatial body-motion similarity (catches wrong arm/turn direction on static shots too!)
        o_sp_grid = np.stack([_resample_1d(o_sp[:, c], 32) for c in range(9)], axis=1)    # (32, 9)
        g_sp_grid = np.stack([_resample_1d(g_sp[:, c], 32) for c in range(9)], axis=1)    # (32, 9)
        o_sf_grid = np.stack([_resample_1d(o_sf[:, c], 32) for c in range(27)], axis=1)   # (32, 27)
        g_sf_grid = np.stack([_resample_1d(g_sf[:, c], 32) for c in range(27)], axis=1)   # (32, 27)
        action_mag_cos = _cosine_similarity(o_sp_grid.reshape(-1), g_sp_grid.reshape(-1))
        action_dir_cos = (_cosine_similarity(o_sf_grid.reshape(-1), g_sf_grid.reshape(-1)) + 1.0) * 0.5
        action_cos = 0.55 * max(0.0, action_mag_cos) + 0.45 * action_dir_cos

        # Handle static-tripod shots accurately: don't penalize cosine similarity of random compression noise
        # when both cameras are genuinely locked off; instead verify steadiness + directional subject motion fidelity!
        if orig_cam_mag < 0.24 and gen_cam_mag < 0.30:
            cam_stability = float(np.clip(1.0 - abs(gen_cam_mag - orig_cam_mag) * 1.4, 0.72, 1.0))
            cos_sim = 0.50 * cam_stability + 0.50 * action_cos
            energy_ratio = gen_sub_mag / orig_sub_mag
        elif orig_cam_mag < 0.24 and gen_cam_mag >= 0.30:
            # Original was locked tripod but generated camera drifted/shook!
            drift_pen = float(np.clip(1.0 - (gen_cam_mag - 0.22) * 0.9, 0.10, 0.85))
            cos_sim = 0.60 * drift_pen + 0.40 * action_cos
            energy_ratio = (gen_cam_mag + gen_sub_mag) / (orig_cam_mag + orig_sub_mag + 1e-4)
        else:
            cam_cos = _cosine_similarity(orig_vec, gen_vec)
            cos_sim = 0.72 * ((cam_cos + 1.0) * 0.5) + 0.28 * action_cos
            energy_ratio = (gen_cam_mag + 0.35 * gen_sub_mag + 1e-4) / (orig_cam_mag + 0.35 * orig_sub_mag + 1e-4)

        # Estimate lead/lag timing offset (ms) via multi-channel normalized cross-correlation over the
        # 27-channel signed spatial flow grid (robust to static backgrounds & catches directional pose lag!)
        o_z = o_sf_grid - np.mean(o_sf_grid, axis=0, keepdims=True)
        g_z = g_sf_grid - np.mean(g_sf_grid, axis=0, keepdims=True)
        if float(np.linalg.norm(o_z)) > 1e-2 and float(np.linalg.norm(g_z)) > 1e-2:
            max_lag = min(6, max(2, int(round(32 * min(0.18, 1.5 / max(1.0, shot.duration_sec))))))
            best_lag = 0
            best_corr = -1e9
            zero_corr = -1e9
            for lag in range(-max_lag, max_lag + 1):
                if lag >= 0:
                    a_s, b_s = o_z[:32 - lag], g_z[lag:]
                else:
                    a_s, b_s = o_z[-lag:], g_z[:32 + lag]
                num = float(np.sum(a_s * b_s))
                den = float(np.linalg.norm(a_s) * np.linalg.norm(b_s)) + 1e-6
                c = num / den
                if lag == 0:
                    zero_corr = c
                if c > best_corr:
                    best_corr = c
                    best_lag = lag
            # Only report a non-zero timing offset when the shifted peak meaningfully beats zero-lag alignment
            if best_corr >= 0.30 and (best_corr - zero_corr) >= 0.06:
                timing_offset_ms = round((best_lag / 32.0) * shot.duration_sec * 1000.0, 1)
            else:
                timing_offset_ms = 0.0

        # Energy proximity factor (1.0 when ratio==1, decays smoothly if too fast or too sluggish)
        energy_sim = float(np.exp(-abs(np.log(max(0.15, min(6.0, energy_ratio)))) * 0.7))
        raw_score = (0.68 * float(np.clip(cos_sim, 0.0, 1.0)) + 0.32 * energy_sim) * 100.0
        cam_score = float(np.clip(raw_score, 0.0, 100.0))

        if cam_score < 68.0:
            issues.append(
                f"运镜/动作轨迹与原片偏差较大（{cam_score:.1f}分），强烈建议在 Flow 中改用「两步锁定法（Pass 1 先留原背景换人衣 → Pass 2 追问换背景）」+ 仅传 flow_input.mp4 与改好首帧 2 个文件"
            )
        if abs(timing_offset_ms) >= 120.0:
            issues.append(
                f"检测到动作节拍偏移约 {timing_offset_ms:+.0f}ms（第 4 步开启「光流 DTW 逐帧对齐」将自动把动作峰值拉回原片帧）"
            )
        if energy_ratio < 0.45:
            issues.append("生成镜头运动偏慢/偏静态，建议在第 4 步开启「运镜轨迹二次物理锁死」或用 Pass 1/2 两步法重抽")
        elif energy_ratio > 2.2:
            issues.append("生成镜头运动过于剧烈，可能出现画面抖动或服装模糊")

    # 2. Multi-frame visual anchor & temporal consistency (start vs anchor + start↔mid↔end garment/color stability)
    anchor_score = 85.0
    anchor_rel = shot.edited_start_frame_path or project.assets.garment_front_path
    cap = cv2.VideoCapture(str(gen_abs))
    total_gen_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    active_gen_frames = total_gen_frames
    if (
        shot.flow_pad_tail_sec > 0.05
        and shot.flow_input_duration_sec > 0
        and abs(gen_meta.duration_sec - float(shot.flow_input_duration_sec)) <= 0.30
    ):
        keep_r = max(0.25, min(1.0, float(shot.duration_sec) / float(shot.flow_input_duration_sec)))
        active_gen_frames = max(3, int(round(total_gen_frames * keep_r)))

    def _read_at(f_idx: int) -> Optional[np.ndarray]:
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, min(max(0, total_gen_frames - 1), f_idx)))
        ok_f, fr = cap.read()
        return fr if (ok_f and fr is not None) else None

    gen_first = _read_at(0)
    gen_mid = _read_at(active_gen_frames // 2) if active_gen_frames >= 6 else None
    gen_end = _read_at(int(active_gen_frames * 0.90)) if active_gen_frames >= 6 else None
    cap.release()

    temporal_consistency: Optional[float] = None
    if gen_first is not None and gen_mid is not None and gen_end is not None:
        # Measure start↔mid and start↔end subject-crop color stability (detects mid-clip outfit drift/flicker!)
        s_mid = _image_hsv_similarity(gen_first, gen_mid, center_crop=True)
        s_end = _image_hsv_similarity(gen_first, gen_end, center_crop=True)
        temporal_consistency = 0.55 * s_mid + 0.45 * s_end

    if anchor_rel and (project_dir / anchor_rel).exists():
        anchor_img = cv2.imread(str(project_dir / anchor_rel))
        if anchor_img is not None and gen_first is not None:
            full_sim = _image_hsv_similarity(anchor_img, gen_first, center_crop=False)
            body_sim = _image_hsv_similarity(anchor_img, gen_first, center_crop=True)
            start_anchor_sim = 0.55 * full_sim + 0.45 * body_sim
            if temporal_consistency is not None:
                anchor_score = 0.65 * start_anchor_sim + 0.35 * temporal_consistency
            else:
                anchor_score = start_anchor_sim
            if anchor_score < 60.0:
                issues.append(f"首帧或中尾段色调/服装与锚点参考图一致性偏低（{anchor_score:.1f}分），请核对服装颜色与版型是否中途漂移")
    elif temporal_consistency is not None:
        # Even without an edited start anchor, still catch severe mid-clip garment/lighting flicker
        anchor_score = float(np.clip(temporal_consistency, 0.0, 100.0))
        if temporal_consistency < 58.0:
            issues.append(f"检测到片段中后段画面/服装色调漂移明显（时序一致性 {temporal_consistency:.1f}分），建议改用两步锁定法重抽")

    # 3. Duration match info
    expected_dur = float(shot.flow_input_duration_sec) if shot.flow_input_duration_sec > 0 else shot.duration_sec
    dur_diff = min(abs(gen_meta.duration_sec - shot.duration_sec), abs(gen_meta.duration_sec - expected_dur))
    duration_match = dur_diff <= 0.35
    if not duration_match:
        issues.append(
            f"生成时长 {gen_meta.duration_sec:.2f}s vs 预期 {expected_dur:.2f}s（第 4 步 DTW 对齐将自动校准节拍）"
        )

    # 4. Optional VLM hook (e.g., Qwen3-VL / Gemini Vision for semantic garment & logo inspection)
    vlm_notes: Optional[str] = None
    if vlm_hook is not None:
        vlm_notes = vlm_hook(project, shot, project_dir)

    passed = cam_score >= 62.0 and anchor_score >= 60.0
    return QAMetrics(
        checked=True,
        camera_fidelity_score=round(cam_score, 1),
        motion_energy_ratio=round(energy_ratio, 2),
        visual_anchor_score=round(anchor_score, 1),
        timing_offset_ms=timing_offset_ms,
        duration_match=duration_match,
        generated_duration_sec=round(gen_meta.duration_sec, 3),
        passed=passed,
        issues=issues,
        vlm_notes=vlm_notes,
    )

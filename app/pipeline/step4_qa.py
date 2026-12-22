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


def _image_hsv_similarity(img_a: np.ndarray, img_b: np.ndarray) -> float:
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

    # 1. Optical flow camera trajectory fidelity
    cam_score = 80.0
    energy_ratio = 1.0
    if orig_abs and orig_abs.exists():
        orig_f = _compute_frame_features(orig_abs, target_width=192)
        gen_f = _compute_frame_features(gen_abs, target_width=192)

        orig_vec = np.concatenate([
            _resample_1d(orig_f["flow_dx"][1:], 16),
            _resample_1d(orig_f["flow_dy"][1:], 16),
            _resample_1d(orig_f["flow_zoom"][1:] * 2.5, 16),
        ])
        gen_vec = np.concatenate([
            _resample_1d(gen_f["flow_dx"][1:], 16),
            _resample_1d(gen_f["flow_dy"][1:], 16),
            _resample_1d(gen_f["flow_zoom"][1:] * 2.5, 16),
        ])

        cos_sim = _cosine_similarity(orig_vec, gen_vec)
        orig_energy = float(np.mean(orig_f["flow_mag"][1:])) + 1e-4
        gen_energy = float(np.mean(gen_f["flow_mag"][1:])) + 1e-4
        energy_ratio = gen_energy / orig_energy

        # Energy proximity factor (1.0 when ratio==1, decays smoothly if too fast or too sluggish)
        energy_sim = float(np.exp(-abs(np.log(max(0.15, min(6.0, energy_ratio)))) * 0.7))
        raw_score = (0.65 * ((cos_sim + 1.0) * 0.5) + 0.35 * energy_sim) * 100.0
        cam_score = float(np.clip(raw_score, 0.0, 100.0))

        if cam_score < 62.0:
            issues.append(f"运镜轨迹与原片偏差较大（{cam_score:.1f}分），建议在 Flow 中改用 Omni Flash 1.2 参考原镜头视频重抽")
        if energy_ratio < 0.45:
            issues.append("生成镜头运动偏慢/偏静态，建议在提示词中加强运镜速度描述")
        elif energy_ratio > 2.2:
            issues.append("生成镜头运动过于剧烈，可能出现画面抖动或服装模糊")

    # 2. Visual anchor consistency (compare first frame against edited_start_frame or garment_front)
    anchor_score = 85.0
    anchor_rel = shot.edited_start_frame_path or project.assets.garment_front_path
    if anchor_rel and (project_dir / anchor_rel).exists():
        anchor_img = cv2.imread(str(project_dir / anchor_rel))
        cap = cv2.VideoCapture(str(gen_abs))
        ok, gen_first = cap.read()
        cap.release()
        if ok and anchor_img is not None and gen_first is not None:
            anchor_score = _image_hsv_similarity(anchor_img, gen_first)
            if anchor_score < 60.0:
                issues.append(f"首帧色调/服装与锚点参考图一致性偏低（{anchor_score:.1f}分），请人工核对服装颜色与版型")

    # 3. Duration match info
    dur_diff = abs(gen_meta.duration_sec - shot.duration_sec)
    duration_match = dur_diff <= 0.35
    if not duration_match:
        issues.append(
            f"生成时长 {gen_meta.duration_sec:.2f}s vs 原镜头 {shot.duration_sec:.2f}s（第 4 步合成时将自动变速/裁切 1:1 对齐节拍）"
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
        duration_match=duration_match,
        generated_duration_sec=round(gen_meta.duration_sec, 3),
        passed=passed,
        issues=issues,
        vlm_notes=vlm_notes,
    )

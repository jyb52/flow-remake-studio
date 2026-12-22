from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path
from typing import Tuple

from ..models import FlowModeType, ProjectData, ReplacementAssets, ShotInfo


def _recommend_flow_settings(shot: ShotInfo) -> Tuple[str, FlowModeType, int]:
    """Recommend best Google Flow (Dec 2026) model, mode, and clip length for a single shot."""
    dur = shot.duration_sec
    cam = shot.camera.motion_type

    # Google Flow (post Dec 5, 2026) supports Omni Flash 1.2 (3-15s, V2V + Frames + Ingredients)
    # and Veo 3.1 Lite (4/6/8s, Frames + Ingredients).
    # For 1:1 camera/action replication, Omni Flash 1.2 Video-to-Video / Reference Video is strongest.
    omni_dur = int(max(3, min(15, math.ceil(dur))))

    if cam in ("static", "push_in", "pull_out") and dur <= 6.0:
        # Smooth predictable camera -> Frames to Video works cleanly and locks garment on both ends
        return "Omni Flash 1.2 (或 Veo 3.1 Lite)", "frames_to_video", max(4, min(8, omni_dur))
    return "Omni Flash 1.2", "omni_v2v", omni_dur


def build_prompts_for_shot(shot: ShotInfo, assets: ReplacementAssets, total_shots: int) -> ShotInfo:
    """Generate Step 2 Nano Banana keyframe prompt and Step 3 Google Flow video prompt."""
    model_name, mode, rec_dur = _recommend_flow_settings(shot)
    shot.recommended_flow_model = model_name
    shot.recommended_flow_mode = mode
    shot.recommended_flow_duration = rec_dur

    cat_en = {
        "fashion": "fashion lookbook / OOTD try-on commercial video",
        "ecommerce_product": "high-conversion e-commerce product showcase video",
        "lifestyle": "cinematic social media lifestyle short video",
    }[assets.category]

    extra_note = f" Additional shot action note: {shot.shot_note_zh}." if shot.shot_note_zh.strip() else ""

    # Step 2: Nano Banana 3 / Nano Banana Pro keyframe edit prompt (strictly preserves framing & pose)
    shot.keyframe_prompt_en = (
        f"Edit this exact reference keyframe ({shot.shot_id}_start.png) for a {cat_en}. "
        f"STRICTLY preserve ONLY the human pose, body proportion, hand position, head angle, framing scale, and camera perspective of the original frame. "
        f"DO NOT keep the original person's face, identity, or hair — 100% replace the person with the target model ({assets.model_desc}); "
        f"dress the model in the exact target outfit/product from the garment reference ({assets.garment_desc}) — "
        f"keep every fabric texture, stitch, silhouette, button count, collar lining, print, and label 100% faithful without altering logos or colors; "
        f"replace the entire background environment with ({assets.background_desc}), adapting the background's optical focal length, perspective scale, "
        f"and natural depth-of-field bokeh to match the original shot framing (never paste an unscaled wide background behind a close-up), "
        f"with realistic natural lighting direction, matching smartphone grain, and grounded shadows. "
        f"Photorealistic 4K commercial photography, crisp focus, natural skin texture, zero AI artifacts.{extra_note}"
    )

    shot.keyframe_prompt_zh = (
        f"【Google Flow -> Nano Banana 3 / Pro 关键帧改图】\n"
        f"输入参考图：@{shot.shot_id}_start.png + @新模特图 + @服装/商品图 + @新背景图\n"
        f"指令要点：严格锁定原帧人物姿势、站位、景别与机位透视，彻底替换掉原片人脸（禁止保留原博主五官），换为「{assets.model_desc}」；"
        f"换上「{assets.garment_desc}」（版型、面料纹理、领口/纽扣数量/格纹/图案 100% 还原不变形）；"
        f"背景替换为「{assets.background_desc}」，并按当前景别（全景/中景/特写）自动匹配背景透视缩放与自然景深虚化，保持原背景真实光影与脚底阴影。"
    )

    # Step 3: Google Flow Video Generation Prompt (Omni Flash 1.2 / Veo 3.1 Lite)
    cam_en = shot.camera.motion_prompt_en
    cam_zh = shot.camera.motion_label_zh

    if mode == "omni_v2v":
        mode_hint_en = (
            f"Using {shot.shot_id}.mp4 as the exact motion and camera trajectory reference and the edited anchor frame "
            f"({shot.shot_id}_edited_start.png) as visual appearance lock: "
        )
        mode_hint_zh = (
            f"【Google Flow -> Omni Flash 1.2（视频参考/重绘模式，时长设为 {rec_dur}s，建议先 360p 测款满意后 0 积分升 1080p）】\n"
            f"上传：原镜头 `{shot.shot_id}.mp4`（作 1:1 运镜与动作参考）+ 改好首帧 `{shot.shot_id}_edited_start.png` + 服装正反面图"
        )
    elif mode == "frames_to_video":
        mode_hint_en = (
            f"Animate seamlessly from the edited start frame to the edited end frame while matching the exact pacing of {shot.shot_id}.mp4: "
        )
        mode_hint_zh = (
            f"【Google Flow -> Video > Frames（首尾帧模式，模型选 {model_name}，时长 {rec_dur}s）】\n"
            f"上传：首帧 `{shot.shot_id}_edited_start.png`（可选尾帧 `{shot.shot_id}_edited_end.png`）"
        )
    else:
        mode_hint_en = "Using the uploaded model, outfit, and background ingredients as strict visual references: "
        mode_hint_zh = (
            f"【Google Flow -> Video > Ingredients（参考素材模式，模型选 {model_name}，时长 {rec_dur}s）】\n"
            f"上传：@新模特 + @服装/商品 + @新背景"
        )

    shot.flow_prompt_en = (
        f"{mode_hint_en}"
        f"Shot {shot.index}/{total_shots} ({shot.duration_sec:.1f}s) of a {cat_en}. "
        f"Camera movement: {cam_en}. "
        f"The target model ({assets.model_desc}) naturally performs the exact body movement, stride, and posture timing "
        f"in the new environment ({assets.background_desc}). "
        f"Keep the outfit/product ({assets.garment_desc}) 100% consistent in shape, color, fabric drape, and details across every frame with zero flickering or morphing. "
        f"Natural cinematic lighting, realistic cloth physics, crisp live-action skin texture, no background music (mute/ambience only).{extra_note}"
    )

    trans_note = ""
    if shot.transition_out:
        trans_note = (
            f"\n转场提示：本镜头末尾将衔接「{shot.transition_out.label_zh}」"
            f"（由本工具第 4 步用物理光流/FFmpeg 自动还原，在 Flow 里只需把本单镜头主体拍稳，不要在提示词里写花哨转场！）"
        )

    shot.flow_prompt_zh = (
        f"{mode_hint_zh}\n"
        f"运镜还原：{cam_zh}（原片时长 {shot.duration_sec:.2f}s，均速幅值 {shot.camera.mean_magnitude}）\n"
        f"画面约束：严格保持人物脸部与「{assets.garment_desc}」版型、纹理、颜色全程一致不闪烁，自然布料垂坠物理，无配乐。{trans_note}"
    )
    return shot


def generate_all_prompts(proj: ProjectData) -> ProjectData:
    total = len(proj.shots)
    for shot in proj.shots:
        build_prompts_for_shot(shot, proj.assets, total)
    return proj


def export_flow_task_pack(proj: ProjectData, project_dir: Path) -> str:
    """Bundle all shots, keyframes, uploaded assets, JSON manifest, and FLOW_OPERATIONS_GUIDE.md into a ZIP."""
    zip_rel = f"exports/{proj.project_id}_google_flow_pack.zip"
    zip_abs = project_dir / zip_rel
    zip_abs.parent.mkdir(parents=True, exist_ok=True)

    guide_lines = [
        f"# Google Flow 1:1 复刻任务操作清单 — {proj.name}",
        "",
        f"- 原视频：`{proj.video_meta.filename if proj.video_meta else '未知'}`（总时长 `{proj.video_meta.duration_sec if proj.video_meta else 0}s`，共 `{len(proj.shots)}` 个单镜头）",
        f"- 目标品类：`{proj.assets.category}` | 画幅：`{proj.assets.aspect_ratio}`",
        "- **Google Flow 省积分技巧**：在 `flow.google.com` 使用 **Omni Flash 1.2** 时，建议先选 **360p** 生成测试动作与服装一致性（仅 1/3 积分），确认满意后点击免费升 **1080p** 下载！",
        "- **重要原则**：在 Google Flow 中只把每个单镜头拍稳，**不要写转场提示词**；所有甩镜/变焦/黑屏卡点转场和原片音轨，下载回本工具第 4 步自动 1:1 合成！",
        "",
        "---",
        "",
    ]

    manifest = {
        "project_id": proj.project_id,
        "name": proj.name,
        "assets": proj.assets.model_dump(),
        "shots": [],
    }

    with zipfile.ZipFile(zip_abs, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Replacement assets
        for field_name, label in [
            ("model_image_path", "model"),
            ("garment_front_path", "garment_front"),
            ("garment_back_path", "garment_back"),
            ("product_detail_path", "product_detail"),
            ("background_image_path", "background"),
        ]:
            rel = getattr(proj.assets, field_name)
            if rel and (project_dir / rel).exists():
                ext = Path(rel).suffix
                zf.write(project_dir / rel, f"03_replacement_assets/{label}{ext}")

        # 2. Per-shot clips, keyframes, edited frames & guide
        for shot in proj.shots:
            if shot.clip_path and (project_dir / shot.clip_path).exists():
                zf.write(project_dir / shot.clip_path, f"01_original_shots/{shot.shot_id}.mp4")
            for kf_attr, suffix in [
                ("start_frame_path", "start.png"),
                ("mid_frame_path", "mid.png"),
                ("end_frame_path", "end.png"),
            ]:
                rel = getattr(shot, kf_attr)
                if rel and (project_dir / rel).exists():
                    zf.write(project_dir / rel, f"02_keyframes/{shot.shot_id}_{suffix}")
            for ef_attr, suffix in [
                ("edited_start_frame_path", "edited_start.png"),
                ("edited_end_frame_path", "edited_end.png"),
            ]:
                rel = getattr(shot, ef_attr)
                if rel and (project_dir / rel).exists():
                    zf.write(project_dir / rel, f"04_edited_keyframes/{shot.shot_id}_{suffix}")

            guide_lines.extend([
                f"## 镜头 {shot.index:02d}（`{shot.shot_id}` | {shot.start_sec:.2f}s → {shot.end_sec:.2f}s | 时长 {shot.duration_sec:.2f}s）",
                f"- **原片运镜**：{shot.camera.motion_label_zh}（`{shot.camera.motion_type}`）",
                f"- **推荐 Flow 模式**：`{shot.recommended_flow_model}` / `{shot.recommended_flow_mode}` / 建议时长 `{shot.recommended_flow_duration}s`",
                f"- **末尾转场**：{shot.transition_out.label_zh if shot.transition_out else '片尾结束'}",
                "",
                "### 步骤 2：Nano Banana 关键帧改图提示词（先在 Flow 图片模式改首帧）",
                "```text",
                shot.keyframe_prompt_en,
                "```",
                "",
                "### 步骤 3：Google Flow 视频生成提示词",
                "```text",
                shot.flow_prompt_en,
                "```",
                "",
                "---",
                "",
            ])

            manifest["shots"].append({
                "shot_id": shot.shot_id,
                "start_sec": shot.start_sec,
                "end_sec": shot.end_sec,
                "duration_sec": shot.duration_sec,
                "camera": shot.camera.model_dump(),
                "transition_out": shot.transition_out.model_dump() if shot.transition_out else None,
                "recommended_flow_model": shot.recommended_flow_model,
                "recommended_flow_mode": shot.recommended_flow_mode,
                "recommended_flow_duration": shot.recommended_flow_duration,
                "keyframe_prompt_en": shot.keyframe_prompt_en,
                "flow_prompt_en": shot.flow_prompt_en,
            })

        zf.writestr("FLOW_OPERATIONS_GUIDE.md", "\n".join(guide_lines))
        zf.writestr("flow_tasks.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    return zip_rel

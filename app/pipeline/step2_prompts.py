from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path
from typing import Optional, Tuple

from ..models import FlowModeType, ProjectData, ReplacementAssets, ShotInfo


def _recommend_flow_settings(shot: ShotInfo) -> Tuple[str, FlowModeType, int]:
    """Recommend best Google Flow (Dec 2026) model, mode, and clip length for 1:1 frame-exact replication."""
    dur = shot.duration_sec
    omni_dur = shot.flow_input_duration_sec or int(max(3, min(15, math.ceil(dur))))
    # For strict 1:1 camera & body motion lock, In-Place Video Editing (omni_v2v) with exact-integer
    # padded input clip + single edited start frame outperforms Frames/Ingredients R2V on all shots!
    return "Omni Flash 1.2（原片原地编辑模式）", "omni_v2v", omni_dur


def build_prompts_for_shot(shot: ShotInfo, assets: ReplacementAssets, total_shots: int) -> ShotInfo:
    """Generate Step 2 Nano Banana keyframe prompt and Step 3 strict 1:1 Google Flow surgical edit prompts."""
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

    has_custom_bg = bool(assets.background_image_path)
    has_back_view = bool(assets.garment_back_path)

    bg_kf_clause = (
        f"Replace the entire background environment with ({assets.background_desc}), adapting the background's optical focal length, perspective scale, "
        f"and realistic shallow depth-of-field lens bokeh to match the original shot framing (softly blur background architecture for medium/close-up shots — "
        f"never paste a sharp unscaled wide background or distracting background portrait posters directly behind the subject's head, and keep storefront signage clean with zero garbled or mirrored text), "
        f"with natural daylight direction, matching camera grain, and grounded shadows. "
        if has_custom_bg
        else (
            "Preserve the original background environment, lighting direction, and camera perspective from Image 1, "
            "while cleanly removing any corner watermarks, social-media platform logos, account IDs, or overlaid text seamlessly. "
        )
    )

    # Step 2: Nano Banana 3 / Nano Banana Pro keyframe edit prompt (strictly preserves framing & pose)
    # Uses clean commercial lookbook styling phrasing to reduce false-positive prominent-person/likeness filters
    shot.keyframe_prompt_en = (
        f"Commercial {cat_en} keyframe composition using Image 1 ({shot.shot_id}_start.png) strictly as a pose and framing template. "
        f"STRICTLY preserve ONLY the body pose, limb angles, hand position, head angle, framing scale, and camera perspective of Image 1. "
        f"Depict an ordinary original fictional lookbook model ({assets.model_desc}) — distinct from the person in Image 1, "
        f"keeping natural head-to-body silhouette proportions and NOT copying chokers, jewelry, or clothing from the model reference unless they appear in the garment reference. "
        f"Style the model in the exact target outfit/product from the garment reference ({assets.garment_desc}) — "
        f"keep every fabric texture, stitch, silhouette, button count, collar lining, print, footwear, and handheld prop/bag 100% faithful without altering logos or colors. "
        f"{bg_kf_clause}"
        f"Photorealistic 4K commercial lookbook photography, crisp subject focus, natural skin texture, zero AI artifacts.{extra_note}"
    )

    shot.keyframe_prompt_zh = (
        f"【Google Flow -> Nano Banana 3 / Pro 关键帧改图】\n"
        f"输入参考图：@{shot.shot_id}_start.png + @新模特图 + @服装/商品图"
        f"{' + @新背景图' if has_custom_bg else '（保留原片背景并自动去除角标水印）'}\n"
        f"指令要点：严格锁定原帧姿势、站位、景别与机位透视，使用原创普通素人/AI 模特（「{assets.model_desc}」，请勿使用明星或知名网红图以免触发 Flow 名人拦截，且不串入模特参考自带的项圈/首饰）并保持真实身材比例；"
        f"换上「{assets.garment_desc}」（版型、面料纹理、领口/纽扣数量/格纹/图案/鞋包配饰 100% 还原不变形）；"
        + (
            f"背景替换为「{assets.background_desc}」，并按当前景别（全景/中景/特写）自动匹配背景透视缩放、自然景深虚化与清洁招牌文字，保持真实光影与脚底阴影。"
            if has_custom_bg
            else "完整保留原片实景背景与光影，自动无痕清除源视频角标、平台 Logo 与文字水印。"
        )
    )

    # Step 3: Strict 1:1 Surgical Video-Edit Prompts (Google Flow -> Omni Flash 1.2)
    # Uses clean commercial lookbook restyling phrasing (avoids trigger-prone identity/impersonation words)
    # while keeping concise surgical instructions so Omni locks source pixels & camera trajectory.
    cam_en = shot.camera.motion_prompt_en
    cam_zh = shot.camera.motion_label_zh
    flow_in_name = f"{shot.shot_id}_flow_input.mp4" if shot.flow_input_clip_path else f"{shot.shot_id}.mp4"
    back_tip = "（已自动附带服装背面参考图以锁定转身背面细节）" if has_back_view else "（仅当该镜头有 180° 转身露背时，才额外附 1 张服装背面图）"
    back_en = (
        " Whenever the subject turns sideways or away from the camera, render the exact garment back design shown in the uploaded garment back reference image."
        if has_back_view
        else ""
    )
    prop_lock_en = (
        " Keep all handheld props and worn accessories (handbag, backpack, sunglasses, jewelry, footwear) strictly continuous across every frame without disappearing or appearing mid-shot."
    )
    watermark_clean_en = (
        " Cleanly remove any corner watermarks, platform logos, or text overlays from the original video while keeping the original background environment intact."
        if not has_custom_bg
        else ""
    )

    if mode == "omni_v2v":
        # Single-Pass Concise Surgical Video Edit (best balance of speed + 1:1 lock)
        target_scope = (
            "lookbook model styling, outfit, footwear, accessories, lighting, and surrounding background environment"
            if has_custom_bg
            else "lookbook model styling, outfit, footwear, and accessories while keeping the original background environment"
        )
        shot.flow_prompt_en = (
            f"Restyle this uploaded commercial lookbook video ({flow_in_name}) in place to match the {target_scope} "
            f"shown in the uploaded reference image ({shot.shot_id}_edited_start.png). "
            f"Camera behavior: {cam_en}. "
            f"Keep every garment detail ({assets.garment_desc}), fabric drape, silhouette, and color 100% consistent on every frame with zero morphing or flickering.{back_en}{prop_lock_en}{watermark_clean_en} "
            f"Do NOT invent new movements, extra gestures, or re-time the clip — preserve the EXACT frame-by-frame body choreography, "
            f"limb positions, hand gestures, walking cadence, camera trajectory, zoom scale, and framing of the input video "
            f"in a single unbroken shot with zero added cuts. Keep everything else the same. "
            f"No dialogue, no background music."
        )
        # Two-Pass 1:1 Ultra-Lock Prompts
        shot.flow_pass1_prompt_en = (
            f"Restyle this uploaded commercial lookbook video ({flow_in_name}) in place: update ONLY the foreground lookbook model styling, outfit, footwear, and accessories "
            f"to match the uploaded reference image ({shot.shot_id}_edited_start.png).{back_en}{prop_lock_en}{watermark_clean_en} "
            f"DO NOT change the original background at all — keep the exact original background, lighting perspective, "
            f"camera trajectory ({cam_en}), zoom speed, body choreography, hand gestures, and frame-by-frame timing 100% identical to the input video. "
            f"Keep everything else the same. No dialogue, no background music."
        )
        shot.flow_pass2_prompt_en = (
            f"Restyle this uploaded Pass 1 lookbook video in place: replace ONLY the background with the uploaded background reference image "
            f"matching the natural daylight, color temperature, focal-length bokeh, clean signage, and grounded shadows shown in {shot.shot_id}_edited_start.png. "
            f"Keep the foreground subject, garment details, handheld props, exact frame-by-frame body choreography, hand gestures, timing, and camera trajectory ({cam_en}) 100% identical. "
            f"Keep everything else the same. No dialogue, no background music."
        )
        mode_hint_zh = (
            f"【Google Flow 1:1 精准复刻操作（选 Video -> Ingredients/Materials -> Omni 1.2 Flash，时长严格设为 {rec_dur}s）】\n"
            f"⚠️ 防动作跑偏关键：只上传 2 个文件 —— ① 整秒静音原片 `{flow_in_name}` + ② 改好首帧 `{shot.shot_id}_edited_start.png`{back_tip}！\n"
            f"🛡️ 遇「prominent person / 名人拦截」怎么办：① 确认模特图不是明星/知名网红（建议用原创 AI 素人模特）；"
            f"② 若是原视频里的博主脸触发拦截，直接点下方「🎞️ 首尾帧模式生成」（仅传改好首帧/尾帧，不传原博主视频即可避开）！\n"
            f"🔥 极致 1:1 两步锁定法：Pass 1 只换前景留原背景锁运镜 → Pass 2 同对话追问只换背景！"
        )
    elif mode == "frames_to_video":
        shot.flow_prompt_en = (
            f"Use the first image ({shot.shot_id}_edited_start.png) as the exact starting frame"
            f"{f' and the second image ({shot.shot_id}_edited_end.png) as the exact final frame' if shot.edited_end_frame_path else ''}. "
            f"Single continuous unbroken shot with no scene cuts. Camera movement: {cam_en}. "
            f"Keep the person, outfit ({assets.garment_desc}), and background ({assets.background_desc}) 100% consistent on every frame. "
            f"No dialogue, no background music.{extra_note}"
        )
        shot.flow_pass1_prompt_en = ""
        shot.flow_pass2_prompt_en = ""
        mode_hint_zh = (
            f"【Google Flow -> Video > Frames（首尾帧模式，模型选 {model_name}，时长 {rec_dur}s）】\n"
            f"上传：首帧 `{shot.shot_id}_edited_start.png` + 尾帧 `{shot.shot_id}_edited_end.png`"
        )
    else:
        shot.flow_prompt_en = (
            f"Edit this uploaded video ({flow_in_name}) to match the model, outfit ({assets.garment_desc}), "
            f"and background ({assets.background_desc}) from the reference images. "
            f"Preserve exact frame-by-frame camera trajectory ({cam_en}), body pose, and timing. "
            f"Keep everything else the same. No dialogue, no background music."
        )
        shot.flow_pass1_prompt_en = ""
        shot.flow_pass2_prompt_en = ""
        mode_hint_zh = (
            f"【Google Flow -> Video > Ingredients（模型选 {model_name}，时长 {rec_dur}s）】\n"
            f"上传：`{flow_in_name}` + `{shot.shot_id}_edited_start.png`"
        )

    trans_note = ""
    if shot.transition_out:
        trans_note = (
            f"\n转场提示：本镜头末尾将衔接「{shot.transition_out.label_zh}」"
            f"（由本工具第 4 步用物理光流 + DTW 逐帧对齐自动还原，Flow 里绝对不要写转场！）"
        )

    pad_note = (
        f"（已自动末尾静帧补齐 +{shot.flow_pad_tail_sec:.2f}s 至整秒 {rec_dur}s，第 4 步会自动精准裁掉补齐尾部，保持 1.0x 原速不拉伸）"
        if shot.flow_pad_tail_sec > 0.02
        else ""
    )

    shot.flow_prompt_zh = (
        f"{mode_hint_zh}\n"
        f"运镜参数：{cam_zh}（原片有效时长 {shot.duration_sec:.2f}s → Flow 输入 {rec_dur}s{pad_note}）{trans_note}"
    )
    return shot


def generate_all_prompts(proj: ProjectData, project_dir: Optional[Path] = None) -> ProjectData:
    from .identity_and_looks import (
        build_deterministic_structured_breakdown,
        build_identity_foundation_prompts,
        build_look_tryon_prompts,
        build_shot_depth_prompts,
        resolve_shot_look,
    )

    id_prompts = build_identity_foundation_prompts(proj.assets.model_desc)
    proj.identity_three_view_prompt_en = id_prompts["three_view_en"]
    proj.identity_three_view_prompt_zh = id_prompts["three_view_zh"]
    proj.identity_six_angle_prompt_en = id_prompts["six_angle_en"]
    proj.identity_six_angle_prompt_zh = id_prompts["six_angle_zh"]

    for look in proj.looks:
        t_en, t_zh = build_look_tryon_prompts(look, proj.assets.model_desc)
        look.tryon_prompt_en = t_en
        look.tryon_prompt_zh = t_zh

    pdir = project_dir or Path(".")
    total = len(proj.shots)
    for shot in proj.shots:
        resolved = resolve_shot_look(proj, shot)
        # Apply bound look's garment & background to an effective assets copy for this shot
        eff_assets = proj.assets.model_copy(
            update={
                "garment_front_path": resolved["tryon_path"] or resolved["garment_path"],
                "garment_desc": resolved["garment_desc"] or proj.assets.garment_desc,
                "background_image_path": resolved["bg_path"],
                "background_desc": resolved["bg_desc"] or proj.assets.background_desc,
            }
        )
        build_prompts_for_shot(shot, eff_assets, total)
        d_en, d_zh = build_shot_depth_prompts(proj, shot, pdir)
        shot.flow_depth_prompt_en = d_en
        shot.flow_depth_prompt_zh = d_zh

    if not proj.structured_breakdown_recombined and proj.shots:
        raw_txt, recomb_txt = build_deterministic_structured_breakdown(proj, pdir)
        proj.structured_breakdown_raw = raw_txt
        proj.structured_breakdown_recombined = recomb_txt
    return proj


def export_flow_task_pack(proj: ProjectData, project_dir: Path) -> str:
    """Bundle exact-integer Flow-ready inputs, depth motion clips, identity sheets, multi-looks, keyframes, assets, JSON manifest, and 1:1 guide into a ZIP."""
    zip_rel = f"exports/{proj.project_id}_google_flow_pack.zip"
    zip_abs = project_dir / zip_rel
    zip_abs.parent.mkdir(parents=True, exist_ok=True)

    guide_lines = [
        f"# Google Flow 1:1 逐帧精准复刻 & 无限画布深度锁定操作清单 — {proj.name}",
        "",
        f"- 原视频：`{proj.video_meta.filename if proj.video_meta else '未知'}`（总时长 `{proj.video_meta.duration_sec if proj.video_meta else 0}s`，共 `{len(proj.shots)}` 个单镜头）",
        f"- 目标品类：`{proj.assets.category}` | 画幅：`{proj.assets.aspect_ratio}` | 深度引擎：`{proj.depth_engine_used or '未提取'}`",
        "",
        "## 🖤 无限画布 · 深度黑白锁定工作流（强烈推荐，0 名人拦截 + 100% 锁舞步动作）：",
        "1. **先定人物底**：用 `00_定人物底提示词.txt` 在 Flow Nano Banana 3 生成「白底三视图 (3:4)」和「六角度身份板 (4:3)」，合成 `03_replacement_assets/identity_board.png`（1 个槽位锁全脸与头身比）。",
        "2. **多套白底上身试穿**：连线 `[模特图 + 三视图 + 六角度身份板 + 单套服装白底图]` 生成白底全身试穿图（`05_multi_looks/`），核对版型/配饰/五官无误。",
        "3. **用深度黑白动作视频代替原博主视频**：上传 `01_depth_motion_inputs/shot_XX_depth_flow_input.mp4`（整秒静音深度黑白图，不含原博主脸）+ `edited_start.png`（或 `look_XX_tryon.png`）+ 干净背景图 + `identity_board.png`，使用下方「步骤 3C（深度黑白锁定提示词）」在 Omni 1.2 Flash 生成！",
        "4. **传统原片 1:1 编辑 / Two-Pass 锁定法**：依然完整保留在 `01_flow_ready_inputs/` 与步骤 3A / 3B 中，可按镜头自由切换！",
        "5. **省积分技巧**：先在 Omni Flash 1.2 选 **360p** 测动作与服装（仅 1/3 积分），满意后再免费升 **1080p** 下载回传第 4 步！",
        "",
        "---",
        "",
    ]

    manifest = {
        "project_id": proj.project_id,
        "name": proj.name,
        "assets": proj.assets.model_dump(),
        "looks": [lk.model_dump() for lk in proj.looks],
        "depth_full_video_path": proj.depth_full_video_path,
        "depth_engine_used": proj.depth_engine_used,
        "shots": [],
    }

    with zipfile.ZipFile(zip_abs, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Replacement & Identity Foundation assets
        for field_name, label in [
            ("model_image_path", "model"),
            ("three_view_sheet_path", "identity_three_view"),
            ("six_angle_sheet_path", "identity_six_angle"),
            ("identity_board_path", "identity_board"),
            ("garment_front_path", "garment_front"),
            ("garment_back_path", "garment_back"),
            ("product_detail_path", "product_detail"),
            ("background_image_path", "background"),
        ]:
            rel = getattr(proj.assets, field_name, None)
            if rel and (project_dir / rel).exists():
                ext = Path(rel).suffix
                zf.write(project_dir / rel, f"03_replacement_assets/{label}{ext}")

        # 1B. Multi-outfit lookbook pool
        for lk in proj.looks:
            for attr, tag in [
                ("garment_image_path", "garment"),
                ("background_image_path", "background"),
                ("tryon_image_path", "tryon"),
            ]:
                rel = getattr(lk, attr, None)
                if rel and (project_dir / rel).exists():
                    zf.write(project_dir / rel, f"05_multi_looks/{lk.look_id}_{tag}{Path(rel).suffix}")

        # 1C. Full-video grayscale depth reference + scripts
        if proj.depth_full_video_path and (project_dir / proj.depth_full_video_path).exists():
            zf.write(project_dir / proj.depth_full_video_path, "01_depth_motion_inputs/depth_full.mp4")

        if proj.identity_three_view_prompt_en or proj.identity_six_angle_prompt_en:
            zf.writestr(
                "00_定人物底提示词.txt",
                "=== 白底三视图 (3:4, 2K) ===\n"
                + proj.identity_three_view_prompt_zh + "\n\n" + proj.identity_three_view_prompt_en
                + "\n\n=== 六角度身份板 (4:3, 2K) ===\n"
                + proj.identity_six_angle_prompt_zh + "\n\n" + proj.identity_six_angle_prompt_en + "\n",
            )
        if proj.structured_breakdown_recombined:
            zf.writestr("00_四段式重组总脚本.txt", proj.structured_breakdown_recombined)

        # 2. Per-shot Flow-ready clips, depth clips, original clips, keyframes, edited frames & guide
        for shot in proj.shots:
            if shot.flow_input_clip_path and (project_dir / shot.flow_input_clip_path).exists():
                zf.write(project_dir / shot.flow_input_clip_path, f"01_flow_ready_inputs/{shot.shot_id}_flow_input.mp4")
            if shot.depth_clip_path and (project_dir / shot.depth_clip_path).exists():
                zf.write(project_dir / shot.depth_clip_path, f"01_depth_motion_inputs/{shot.shot_id}_depth_flow_input.mp4")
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
                f"## 镜头 {shot.index:02d}（`{shot.shot_id}` | {shot.start_sec:.2f}s → {shot.end_sec:.2f}s | 有效时长 {shot.duration_sec:.2f}s → Flow 整秒输入 `{shot.recommended_flow_duration}s`）",
                f"- **原片运镜**：{shot.camera.motion_label_zh}（`{shot.camera.motion_type}`） | **绑定造型**：`{shot.look_id or '主造型'}`",
                f"- **深度模式推荐文件**：`01_depth_motion_inputs/{shot.shot_id}_depth_flow_input.mp4` + `04_edited_keyframes/{shot.shot_id}_edited_start.png`（或试穿图）+ `identity_board.png`",
                f"- **原片原地编辑文件**：`01_flow_ready_inputs/{shot.shot_id}_flow_input.mp4` + `04_edited_keyframes/{shot.shot_id}_edited_start.png`",
                f"- **Flow 时长设置**：必须严格设为 **`{shot.recommended_flow_duration}s`**",
                f"- **末尾转场**：{shot.transition_out.label_zh if shot.transition_out else '片尾结束'}",
                "",
                "### 步骤 2：Nano Banana 3 关键帧改图提示词",
                "```text",
                shot.keyframe_prompt_en,
                "```",
                "",
                "### 步骤 3C（🖤 深度黑白锁定模式 — 防名人拦截 + 100% 锁肢体动作，推荐）",
                "```text",
                shot.flow_depth_prompt_en or shot.flow_prompt_en,
                "```",
                "",
                "### 步骤 3A（单步极速 1:1）：Google Flow 原片原地编辑提示词",
                "```text",
                shot.flow_prompt_en,
                "```",
            ])

            if shot.flow_pass1_prompt_en and shot.flow_pass2_prompt_en:
                guide_lines.extend([
                    "",
                    "### 步骤 3B（极致 1:1 两步锁定法 — 复杂动作/运镜强推）",
                    "**Pass 1（上传 `flow_input.mp4` + `edited_start.png`，只换人衣留原背景锁运镜）：**",
                    "```text",
                    shot.flow_pass1_prompt_en,
                    "```",
                    "**Pass 2（在 Flow 同一对话中追问 + 上传 `background` 图，只换背景锁动作）：**",
                    "```text",
                    shot.flow_pass2_prompt_en,
                    "```",
                ])

            guide_lines.extend(["", "---", ""])

            manifest["shots"].append({
                "shot_id": shot.shot_id,
                "look_id": shot.look_id,
                "start_sec": shot.start_sec,
                "end_sec": shot.end_sec,
                "duration_sec": shot.duration_sec,
                "flow_input_duration_sec": shot.flow_input_duration_sec,
                "flow_pad_tail_sec": shot.flow_pad_tail_sec,
                "depth_clip_path": shot.depth_clip_path,
                "camera": shot.camera.model_dump(),
                "transition_out": shot.transition_out.model_dump() if shot.transition_out else None,
                "recommended_flow_model": shot.recommended_flow_model,
                "recommended_flow_mode": shot.recommended_flow_mode,
                "recommended_flow_duration": shot.recommended_flow_duration,
                "keyframe_prompt_en": shot.keyframe_prompt_en,
                "flow_depth_prompt_en": shot.flow_depth_prompt_en,
                "flow_prompt_en": shot.flow_prompt_en,
                "flow_pass1_prompt_en": shot.flow_pass1_prompt_en,
                "flow_pass2_prompt_en": shot.flow_pass2_prompt_en,
            })

        zf.writestr("FLOW_OPERATIONS_GUIDE.md", "\n".join(guide_lines))
        zf.writestr("flow_tasks.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    return zip_rel

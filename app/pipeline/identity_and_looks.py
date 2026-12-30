from __future__ import annotations

"""
Infinite-Canvas Identity Foundation & Multi-Outfit Lookbook Workflow (`定人物底 + 多套上身试穿 + 4段式结构化脚本`).

Directly implements the 4-stage live-action fashion lookbook workflow tailored for Google Flow:
  1. Model Identity Foundation (`定人物底`):
     - 3:4 White-Background 3-View Turnaround Sheet (`白底三视图`) — locks head-to-body ratio, shoulder/waist/hip proportions.
     - 4:3 6-Angle Identity Sheet (`六角度身份板`) — locks facial structure, hairline, and hairstyle across all head angles.
     - Auto-composited 3-in-1 Identity Anchor Board (`identity_board.png`) — packs all 3 references into ONE Google Flow Ingredient slot!
  2. Multi-Outfit White-BG Try-On Pool (`多套穿搭上身试穿`):
     - Supports 1 to N complete outfits (e.g. Look 1 居家素颜睡衣 -> Look 2/3/4 雪地冬日穿搭合集), each paired with its own clean background.
     - Generates pure white-background full-body standing try-on renders (`look_XX_tryon.png`) for pre-video QA.
  3. Per-Shot Look Binding & Offline 4-Part Structured Breakdown Generator.
"""

from pathlib import Path
from typing import Optional, Tuple

from PIL import Image, ImageOps

from ..models import OutfitLook, ProjectData, ShotInfo


def build_identity_foundation_prompts(model_desc: str) -> dict[str, str]:
    """Generate clean commercial bilingual prompts for 3:4 Three-View Turnaround + 4:3 Six-Angle Identity Sheet."""
    desc = (model_desc or "ordinary original fictional young East Asian female fashion lookbook model").strip()

    three_view_en = (
        f"Commercial fashion studio full-body 3-view turnaround proportion reference sheet (3:4 vertical, crisp 2K photography) "
        f"based strictly on the uploaded model headshot as the sole reference for an ordinary original fictional lookbook model ({desc}). "
        f"Pure seamless white studio background. Show the exact same model standing naturally in three aligned full-body views side by side: "
        f"left = front view, center = 90-degree side profile view, right = full back view. "
        f"Wearing a simple fitted plain black sleeveless tank top and plain black fitted shorts, barefoot or flat neutral shoes, "
        f"with subtle thin horizontal alignment guidelines marking head top, shoulder line, bust, natural waist, hip, knee, and ankle "
        f"so exact head-to-body ratio, shoulder width, waist-to-hip proportion, and leg length are locked consistently across all three views. "
        f"Even neutral softbox studio lighting, natural realistic skin texture, crisp focus, zero watermarks, zero extra people."
    )
    three_view_zh = (
        f"【白底三视图（3:4 竖版 · 2K · 锁头身比与身材比例）】\n"
        f"基于本轮上传的唯一一张模特参考图（{desc}），生成 1 张 3:4 竖版、高清真实棚拍摄影质感的全身三视图人体比例身份板。\n"
        f"纯白无缝背景，画面中同一位模特并排展示正面全身、90°侧面全身、背面全身三个角度，身穿简洁贴身纯黑无袖背心与纯黑贴身短裤，"
        f"保持头顶线、肩线、胸围线、自然腰线、臀线、膝盖线、脚踝线严格水平对齐，锁死真实头身比、肩宽与腿长比例。柔和均匀棚拍光，无水印无多余人物。"
    )

    six_angle_en = (
        f"Commercial fashion studio 6-angle portrait identity reference sheet (4:3 horizontal, 2 rows x 3 columns grid, crisp 2K photography) "
        f"based strictly on the uploaded model headshot as the sole reference for an ordinary original fictional lookbook model ({desc}). "
        f"Pure seamless white background, clean borderless layout with ZERO text, ZERO numbers, ZERO labels, ZERO logos, ZERO borders or watermarks. "
        f"Show the exact same model wearing a plain black tank top from six consistent head-and-shoulders angles: "
        f"top row = straight front view, 45-degree left three-quarter view, 90-degree left side profile; "
        f"bottom row = full back-of-head hair view, 45-degree right three-quarter view, 90-degree right side profile. "
        f"Keep identical facial proportions, eyes, nose, lips, skin tone, hairline, and hairstyle across all 6 panels. "
        f"Even soft studio daylight, realistic natural skin texture, zero AI artifacts."
    )
    six_angle_zh = (
        f"【六角度身份板（4:3 横版 · 2K · 锁360°五官与发型）】\n"
        f"基于本轮上传的唯一一张模特参考图（{desc}），生成 1 张 4:3 横版、2行3列无缝排版的六角度头像身份板（纯白底、穿简洁纯黑背心）。\n"
        f"上排：正脸、左45°微侧脸、左90°正侧脸；下排：后脑勺发型背影、右45°微侧脸、右90°正侧脸。\n"
        f"严格锁定同一人物的五官比例、肤色、发际线与发型气质，禁止出现任何文字、编号、标题、Logo、边框与水印。"
    )

    return {
        "three_view_en": three_view_en,
        "three_view_zh": three_view_zh,
        "six_angle_en": six_angle_en,
        "six_angle_zh": six_angle_zh,
    }


def build_look_tryon_prompts(look: OutfitLook, model_desc: str) -> tuple[str, str]:
    """Generate clean bilingual prompts for white-BG full-body try-on photo from [model + 3-view + 6-angle + garment]."""
    m_desc = (model_desc or "ordinary original fictional lookbook model").strip()
    g_desc = (look.garment_desc or look.name or "complete outfit set from the flat-lay garment image").strip()

    prompt_en = (
        f"Commercial e-commerce full-body fashion lookbook try-on photograph (3:4 vertical, crisp 2K studio photography) "
        f"on a pure seamless white studio background. "
        f"Keep the EXACT ordinary original fictional lookbook model's face, hairstyle, skin tone, shoulder line, waist-to-hip proportion, "
        f"and head-to-body ratio from the uploaded model portrait, 3-view turnaround sheet, and 6-angle identity sheet ({m_desc}). "
        f"Dress the model head-to-toe in EVERY single piece shown in the uploaded white-background outfit flat-lay image ({g_desc}) — "
        f"including exact top, outerwear, bottom/skirt/pants, footwear, handbag, hat, scarf, gloves, jewelry, or handheld accessories. "
        f"Preserve 100% of the exact fabric texture, knit/plaid/lace pattern, collar cut, button count, logos/embroidery, color tone, and garment silhouette with zero missing accessories. "
        f"Model standing straight facing camera in a clean full-body pose showing head to shoes completely inside frame. "
        f"Even studio softbox lighting, crisp realistic fabric folds, natural skin texture, zero text, zero watermarks."
    )
    prompt_zh = (
        f"【白底全身上身试穿效果图（3:4 · 2K · 核对版型/配饰/五官）】\n"
        f"输入参考：@模特原图 + @白底三视图 + @六角度身份板 + @{look.name}服装白底平铺套图\n"
        f"指令要点：纯白无缝棚拍背景，严格锁定三视图的头身比/肩线/腿长比例与六角度身份板的五官发型（{m_desc}）；"
        f"将服装平铺图中的全套单品（{g_desc}，含上衣/外套/下装/鞋靴/包包/帽子/围巾/配饰）100% 完整穿戴上身，"
        f"正面全身直立、头到鞋完整入画，版型剪裁、面料纹理、纽扣领口与配饰零遗漏不变形。出图后请核对：版型、配饰、五官均过关再进视频！"
    )
    return prompt_en, prompt_zh


def build_identity_board(project: ProjectData, project_dir: Path) -> Optional[str]:
    """
    Stitch available `[model_image | three_view_sheet | six_angle_sheet]` into ONE crisp 16:9 white-BG
    composite `assets/identity_board.png`. Packing all 3 identity anchors into 1 image saves precious
    Google Flow Ingredient slots while preserving 100% face + full-body proportion consistency!
    """
    candidates = []
    for attr in ("model_image_path", "three_view_sheet_path", "six_angle_sheet_path"):
        rel = getattr(project.assets, attr, None)
        if rel and (project_dir / rel).exists():
            candidates.append(project_dir / rel)

    if len(candidates) < 2:
        return None

    target_h = 1080
    pad = 24
    tiles = []
    for p in candidates:
        im = Image.open(p)
        im = ImageOps.exif_transpose(im).convert("RGB")
        scale = target_h / max(1, im.height)
        nw = max(64, int(round(im.width * scale)))
        tiles.append(im.resize((nw, target_h), Image.Resampling.LANCZOS))

    total_w = sum(t.width for t in tiles) + pad * (len(tiles) + 1)
    canvas = Image.new("RGB", (total_w, target_h + pad * 2), (255, 255, 255))
    x = pad
    for t in tiles:
        canvas.paste(t, (x, pad))
        x += t.width + pad

    # Cap width to 2400px for crisp upload speed
    if canvas.width > 2400:
        ratio = 2400.0 / canvas.width
        canvas = canvas.resize((2400, int(round(canvas.height * ratio))), Image.Resampling.LANCZOS)

    out_rel = "assets/identity_board.png"
    out_abs = project_dir / out_rel
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_abs, format="PNG", optimize=True)
    project.assets.identity_board_path = out_rel
    return out_rel


def resolve_shot_look(project: ProjectData, shot: ShotInfo) -> dict[str, Optional[str]]:
    """
    Resolve active outfit & background assets for a shot:
      - If `shot.look_id` matches a look in `project.looks`, use that look's tryon/garment/background.
      - Otherwise fall back cleanly to global `project.assets`.
    """
    look: Optional[OutfitLook] = None
    if shot.look_id:
        look = next((lk for lk in project.looks if lk.look_id == shot.look_id), None)

    garment_path = (look.garment_image_path if (look and look.garment_image_path) else project.assets.garment_front_path)
    garment_desc = (look.garment_desc.strip() if (look and look.garment_desc.strip()) else project.assets.garment_desc)
    bg_path = (look.background_image_path if (look and look.background_image_path) else project.assets.background_image_path)
    bg_desc = (look.background_desc.strip() if (look and look.background_desc.strip()) else project.assets.background_desc)
    tryon_path = look.tryon_image_path if look else None
    look_name = look.name if look else "主穿搭造型"

    return {
        "look_id": look.look_id if look else None,
        "look_name": look_name,
        "garment_path": garment_path,
        "garment_desc": garment_desc,
        "bg_path": bg_path,
        "bg_desc": bg_desc,
        "tryon_path": tryon_path,
    }


def build_shot_depth_prompts(project: ProjectData, shot: ShotInfo, project_dir: Path) -> Tuple[str, str]:
    """Build bilingual Google Flow Omni 1.2 Flash Depth-Lock prompts for one shot."""
    resolved = resolve_shot_look(project, shot)
    depth_name = Path(shot.depth_clip_path).name if shot.depth_clip_path else f"{shot.shot_id}_depth_flow_input.mp4"
    has_tryon = bool(resolved["tryon_path"] and (project_dir / resolved["tryon_path"]).exists())
    has_edited = bool(shot.edited_start_frame_path and (project_dir / shot.edited_start_frame_path).exists())
    has_bg = bool(resolved["bg_path"] and (project_dir / resolved["bg_path"]).exists())
    has_id_board = bool(project.assets.identity_board_path and (project_dir / project.assets.identity_board_path).exists())

    visual_anchor_desc = (
        f"the uploaded real-scene start keyframe ({shot.shot_id}_edited_start.png)"
        if has_edited
        else (
            f"the uploaded full-body try-on lookbook photo ({Path(resolved['tryon_path']).name})"
            if has_tryon
            else "the uploaded model and garment reference images"
        )
    )
    id_clause = (
        " Lock facial features, hairstyle, and full-body head-to-body proportions strictly to the uploaded 3-in-1 identity board (identity_board.png) across all head turns."
        if has_id_board
        else ""
    )
    bg_clause = (
        f" Place the subject naturally inside the uploaded clean background environment ({resolved['bg_desc']}), "
        f"matching optical depth-of-field bokeh, natural daylight direction, realistic smartphone camera grain, and grounded contact shadows."
        if has_bg
        else f" Place the subject in a clean natural environment ({resolved['bg_desc']}) with realistic daylight and grounded shadows."
    )
    choreo = f" Action choreography: {shot.shot_note_zh.strip()}." if shot.shot_note_zh.strip() else ""

    prompt_en = (
        f"Commercial photorealistic smartphone-grade fashion lookbook video following the uploaded grayscale depth map motion video ({depth_name}) "
        f"as the STRICT 1:1 frame-by-frame motion, pose, limb angle, hand gesture, rhythm, and camera trajectory guide. "
        f"Render the foreground subject from {visual_anchor_desc} wearing the exact outfit ({resolved['garment_desc']}) — "
        f"preserve 100% of fabric texture, silhouette, buttons, footwear, handbag, and accessories on every single frame with zero morphing or flickering.{id_clause}{bg_clause} "
        f"Camera behavior: {shot.camera.motion_prompt_en}.{choreo} "
        f"Do NOT output grayscale or depth-map textures — render full natural color live-action footage in a single unbroken shot with zero added cuts, "
        f"zero watermarks, zero text overlays, no dialogue, no background music."
    )

    seg_note = f"\n【分镜重组指引】\n{shot.breakdown_segment_zh.strip()}" if shot.breakdown_segment_zh.strip() else ""
    slot_lines = [
        f"① 深度黑白动作视频：`{depth_name}`（锁 100% 肢体/手势/运镜，不含原博主脸，彻底避开名人拦截！）",
        f"② 造型锚定图：`{shot.shot_id}_edited_start.png`" if has_edited else (f"② 白底上身试穿图：`{Path(resolved['tryon_path']).name}`" if has_tryon else "② 新模特/服装图"),
    ]
    if has_bg:
        slot_lines.append(f"③ 干净实景背景图：`{Path(resolved['bg_path']).name}`")
    if has_id_board:
        slot_lines.append("④ 三合一身份板：`identity_board.png`（原图+三视图+六角度拼板，锁脸不崩）")

    prompt_zh = (
        f"【Google Flow 深度黑白锁定模式（{resolved['look_name']} · 推荐防名人拦截）】\n"
        f"上传素材：\n" + "\n".join(slot_lines) + "\n"
        f"严格按照深度黑白视频的逐帧肢体动作、手势与运镜轨迹（{shot.camera.motion_label_zh}），"
        f"输出全彩苹果原相机实拍质感真人穿搭视频（禁止保留黑白深度画面），服装细节与五官全程一致、无水印无文字。{seg_note}"
    )
    return prompt_en, prompt_zh


def build_deterministic_structured_breakdown(project: ProjectData, project_dir: Path) -> tuple[str, str]:
    """
    Build the exact 4-part structured breakdown (`【一、视频和摘要】`..`【四、分镜生成稿】`) deterministically
    from Step 1 shots + camera metrics + OutfitLooks (used immediately offline or before Gemini VLM enrichment).
    """
    dur = project.video_meta.duration_sec if project.video_meta else sum(s.duration_sec for s in project.shots)
    n_shots = len(project.shots)
    aspect = project.assets.aspect_ratio or "9:16"
    look_list = project.looks if project.looks else []

    raw_lines = [
        "【一、视频和摘要】",
        f"本视频为竖屏 {aspect} 实拍真人穿搭展示视频，总时长约 {dur:.1f} 秒，共拆分为 {n_shots} 个节奏卡点分镜。",
        "全程以单人模特居中构图为主，通过肢体律动、手势变化与干脆硬切/转场衔接完成多镜头穿搭展示。",
        "",
        "【二、全局设定】",
        f"【角色固定锚点】{project.assets.model_desc}。全程锁定同一人物五官、发型、头身比与肤色气质（以白底三视图与六角度身份板为唯一底模）。",
    ]
    if look_list:
        look_desc_str = "；".join(
            f"第{i + 1}套（{lk.name}）：{lk.garment_desc or '以对应上身试穿图为准'}"
            for i, lk in enumerate(look_list)
        )
        bg_desc_str = "；".join(
            f"场景{i + 1}（{lk.name}）：{lk.background_desc or project.assets.background_desc}"
            for i, lk in enumerate(look_list)
        )
    else:
        look_desc_str = project.assets.garment_desc
        bg_desc_str = project.assets.background_desc

    raw_lines += [
        f"【服装造型锚点】{look_desc_str}。",
        f"【场景固定锚点】{bg_desc_str}。",
        "【视觉风格锚点】苹果原相机实拍人像质感，画面清晰自然、肤质真实不塑料，景深适中背景自然虚化，自然光方向统一，画面无字幕无水印无进度条。",
        "【声音锚点】生成阶段关闭对白与背景音乐，最终在第 4 步合片时 1:1 复原原视频无损音轨与卡点节奏。",
        "",
        "【三、分场景设定】",
    ]

    seg_lines = ["", "【四、分镜生成稿】"]
    for s in project.shots:
        res = resolve_shot_look(project, s)
        trans_label = s.transition_out.label_zh if s.transition_out else "结尾定格"
        raw_lines.append(
            f"【场景{s.index:02d} | {s.start_sec:05.1f}s—{s.end_sec:05.1f}s | {s.duration_sec:.1f}秒】"
            f"造型：{res['look_name']}；场景：{res['bg_desc']}；运镜：{s.camera.motion_label_zh}；"
            f"动作要点：{s.shot_note_zh or '严格遵循深度黑白参考视频的逐帧肢体姿态与手势节奏'}；下一镜衔接：{trans_label}。"
        )
        seg_text = (
            f"【镜头{s.index:02d} | {s.start_sec:05.1f}s—{s.end_sec:05.1f}s | {s.duration_sec:.1f}秒】\n"
            f"时长 {s.duration_sec:.1f} 秒，画幅 {aspect}，苹果原相机实拍人像质感。"
            f"人物穿戴「{res['look_name']}」（{res['garment_desc']}），身处「{res['bg_desc']}」。"
            f"运镜为{s.camera.motion_label_zh}（{s.camera.motion_prompt_en}），"
            f"逐帧严格对齐深度黑白视频中的肢体律动、手臂摆动、头部角度与手势节奏"
            f"{f'（{s.shot_note_zh}）' if s.shot_note_zh else ''}。"
            f"转场方式：{trans_label}。"
            f"一致性约束：保持同一人物面容、发型、头身比、服装版型、鞋包配饰与场景透视 100% 稳定，不新增多余人物/文字/Logo/水印，人体结构自然，动作连续无跳变。"
        )
        s.breakdown_segment_zh = seg_text
        seg_lines.append(seg_text)

    full_script = "\n".join(raw_lines + seg_lines)
    return full_script, full_script

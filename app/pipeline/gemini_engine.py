from __future__ import annotations

"""
Official Google Gemini API Engine (`google-genai` SDK >= 3.8.0) for Flow Remake Studio.

Powers optional 1-click automation for:
  - Step 2: Keyframe Anchor Editing via Nano Banana 3 (`gemini-nano-banana-3`) / Nano Banana 2.1 (`gemini-nano-banana-2.1`)
  - Step 3: Shot Video Replication via Gemini Omni 1.2 Flash (`gemini-omni-1.2-flash`)
  - Step 4A: Multimodal VLM Semantic Garment & Identity QA via `gemini-4-hydrogen`

API key resolution order:
  1. Explicit `api_key` argument (in-memory session override from UI)
  2. `GEMINI_API_KEY` environment variable (recommended / secure credential card)
  3. Local `.env` file in project root (gitignored, for user's local computer)
"""

import base64
import mimetypes
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import List, Optional

import cv2
from google import genai
from google.genai import errors, types

from ..models import ProjectData, ShotInfo
from ..storage import BASE_DIR

DEFAULT_IMAGE_MODEL = "gemini-nano-banana-3"
DEFAULT_VIDEO_MODEL = "gemini-omni-1.2-flash"
DEFAULT_QA_VLM_MODEL = "gemini-4-hydrogen"

# Optional in-memory key for current server process (never written to git/project.json)
_RUNTIME_API_KEY: Optional[str] = None


def set_runtime_api_key(key: Optional[str]) -> None:
    global _RUNTIME_API_KEY
    cleaned = (key or "").strip()
    _RUNTIME_API_KEY = cleaned or None


def get_api_key(override: Optional[str] = None) -> Optional[str]:
    if override and override.strip():
        return override.strip()
    if _RUNTIME_API_KEY:
        return _RUNTIME_API_KEY
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    # Check local .env on user's computer
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == "GEMINI_API_KEY" and v.strip():
                    return v.strip().strip('"').strip("'")
    return None


def sanitize_error(err: object) -> str:
    """Redact API keys, tokens, and internal URLs from any error message."""
    if isinstance(err, errors.APIError):
        parts = []
        if getattr(err, "code", None):
            parts.append(str(err.code))
        if getattr(err, "status", None):
            parts.append(f"({err.status})")
        if getattr(err, "message", None):
            parts.append(f": {err.message}")
        err_str = " ".join(parts) if parts else str(err)
    else:
        err_str = str(err or "")

    active_key = get_api_key()
    if active_key and len(active_key) >= 8:
        err_str = err_str.replace(active_key, "[REDACTED_KEY]")

    err_str = re.sub(r"AIza[0-9A-Za-z_\-]{25,}", "[REDACTED_KEY]", err_str)
    err_str = re.sub(r"AQ\.[0-9A-Za-z_\-]{15,}", "[REDACTED_KEY]", err_str)
    err_str = re.sub(r"ya29\.[0-9A-Za-z_\-]+", "[REDACTED_TOKEN]", err_str)
    err_str = re.sub(r"([?&](?:key|api_key|access_token)=)[^&\s\"'<>]+", r"\1[REDACTED]", err_str)
    err_str = re.sub(r"\s+", " ", err_str).strip()
    return err_str[:480]


def _detect_mime(path: Path) -> str:
    ext = path.suffix.lower()
    mapping = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
    }
    if ext in mapping:
        return mapping[ext]
    guess, _ = mimetypes.guess_type(str(path))
    return guess or "application/octet-stream"


def _make_client(api_key: Optional[str] = None, api_version: Optional[str] = None, timeout_ms: int = 300_000) -> genai.Client:
    key = get_api_key(api_key)
    if not key:
        raise RuntimeError("未配置 GEMINI_API_KEY。请在右上角「API 设置」或环境变量中配置 Gemini API 密钥。")
    http_opts: dict = {"timeout": timeout_ms}
    if api_version:
        http_opts["api_version"] = api_version
    return genai.Client(api_key=key, http_options=types.HttpOptions(**http_opts))


def _upload_and_wait(client: genai.Client, local_path: Path, strip_audio: bool = False) -> tuple[str, str]:
    """Upload a local media file via Gemini Files API and poll until ACTIVE."""
    upload_target = local_path
    temp_stripped: Optional[Path] = None
    try:
        if strip_audio:
            temp_stripped = local_path.parent / f"_noaudio_{uuid.uuid4().hex[:8]}.mp4"
            proc = subprocess.run(
                ["ffmpeg", "-y", "-i", str(local_path), "-c:v", "copy", "-an", str(temp_stripped)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if proc.returncode == 0 and temp_stripped.exists():
                upload_target = temp_stripped

        mime = _detect_mime(upload_target)
        f_obj = client.files.upload(
            file=str(upload_target),
            config=types.UploadFileConfig(display_name=upload_target.name, mime_type=mime),
        )
        file_name = f_obj.name
        deadline = time.time() + 300
        interval = 2.0
        while time.time() < deadline:
            cur = client.files.get(name=file_name)
            state_str = cur.state.name if hasattr(cur.state, "name") else str(cur.state)
            if state_str == "ACTIVE":
                uri = (cur.uri or "").split("?")[0]
                return uri, (cur.mime_type or mime)
            if state_str == "FAILED":
                raise RuntimeError(f"Gemini Files API 处理文件失败: {upload_target.name}")
            time.sleep(interval)
            interval = min(interval * 1.25, 10.0)
        raise TimeoutError(f"等待文件 {upload_target.name} 变为 ACTIVE 超时")
    finally:
        if temp_stripped and temp_stripped.exists():
            temp_stripped.unlink(missing_ok=True)


# ─────────────────────────── Step 2: Nano Banana Keyframe Anchor Edit ───────────────────────────

def generate_edited_keyframe_via_api(
    project: ProjectData,
    shot: ShotInfo,
    project_dir: Path,
    frame_role: str = "start",
    image_model: str = DEFAULT_IMAGE_MODEL,
    image_size: str = "2K",
    api_key: Optional[str] = None,
) -> str:
    """
    Use Nano Banana 3 (`gemini-nano-banana-3`) or Nano Banana 2.1 (`gemini-nano-banana-2.1`)
    to edit `shot_XX_start.png` (or `end.png`) while locking pose, framing, and camera angle,
    replacing model + garment + background from the project's uploaded assets.
    """
    role = "end" if frame_role == "end" else "start"
    src_frame_rel = shot.end_frame_path if role == "end" else shot.start_frame_path
    if not src_frame_rel or not (project_dir / src_frame_rel).exists():
        raise FileNotFoundError(f"缺少镜头原片{'尾帧' if role == 'end' else '首帧'}图像")

    use_v1beta = image_model == "gemini-nano-banana-3"
    client = _make_client(
        api_key=api_key,
        api_version="v1beta" if use_v1beta else None,
        timeout_ms=300_000,
    )

    input_parts: List[dict] = []
    role_descriptions: List[str] = []

    def _add_image(rel_path: Optional[str], desc: str) -> None:
        if not rel_path:
            return
        abs_p = project_dir / rel_path
        if not abs_p.exists():
            return
        b64 = base64.b64encode(abs_p.read_bytes()).decode("utf-8")
        idx = len(role_descriptions) + 1
        input_parts.append({"type": "image", "data": b64, "mime_type": _detect_mime(abs_p)})
        role_descriptions.append(f"Image {idx}: {desc}")

    # Image 1 is ALWAYS the exact source video keyframe to lock pose & framing
    _add_image(src_frame_rel, "Original video keyframe (LOCK exact pose, body scale, hand position, framing, and camera angle)")
    _add_image(project.assets.model_image_path, f"Target model face & identity ({project.assets.model_desc})")
    _add_image(project.assets.garment_front_path, f"Target garment/product front view ({project.assets.garment_desc})")
    _add_image(project.assets.garment_back_path, "Target garment back view (use when subject is turned away)")
    _add_image(project.assets.product_detail_path, "Target garment/product fabric & logo close-up detail")
    _add_image(project.assets.background_image_path, f"Target background environment ({project.assets.background_desc})")

    binding_text = "\n".join(role_descriptions)
    prompt = (
        f"Reference image roles:\n{binding_text}\n\n"
        f"Task: {shot.keyframe_prompt_en}\n"
        f"CRITICAL RULES: Keep the EXACT pixel composition, human silhouette location, limb pose, and camera lens angle "
        f"from Image 1. Replace the person, clothing/product, and entire background using the provided reference images. "
        f"Match natural directional lighting and soft ground shadows so the result looks like a real commercial photograph."
    )
    input_parts.append({"type": "text", "text": prompt})

    resp_fmt: dict = {
        "type": "image",
        "aspect_ratio": project.assets.aspect_ratio or "9:16",
        "image_size": image_size,
    }
    if use_v1beta:
        resp_fmt["mime_type"] = "image/png"

    kwargs: dict = {
        "model": image_model,
        "input": input_parts,
        "response_modalities": ["image"],
        "response_format": resp_fmt,
    }
    if image_model == "gemini-nano-banana-3":
        kwargs["generation_config"] = {"thinking_level": "medium"}

    try:
        interaction = client.interactions.create(**kwargs)
    except Exception as e:
        raise RuntimeError(f"Nano Banana 改帧失败: {sanitize_error(e)}")

    out_img = getattr(interaction, "output_image", None)
    if not out_img or not getattr(out_img, "data", None):
        raise RuntimeError("Nano Banana 未返回图片内容，请检查提示词或素材合规性后重试。")

    out_rel = f"edited_frames/{shot.shot_id}_edited_{role}.png"
    out_abs = project_dir / out_rel
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    out_abs.write_bytes(base64.b64decode(out_img.data))
    return out_rel


# ─────────────────────────── Step 3: Gemini Omni 1.2 Flash Video Generation ───────────────────────────

def generate_shot_video_via_api(
    project: ProjectData,
    shot: ShotInfo,
    project_dir: Path,
    resolution: str = "720p",
    mode_override: Optional[str] = None,
    video_model: str = DEFAULT_VIDEO_MODEL,
    api_key: Optional[str] = None,
) -> str:
    """
    Generate a single replicated shot via `gemini-omni-1.2-flash` using the official Interactions API.

    Supported modes:
      - `omni_v2v`: Uploads the original shot video (audio stripped) + up to 6 reference images
        (edited start frame, garment, model, background) and performs guided Video Editing to preserve
        1:1 camera movement & body timing!
      - `frames_to_video`: Uploads edited start frame (+ optional edited end frame, capped at 10s).
      - `ingredients`: Reference-to-video using uploaded asset images + optional short reference video.
    """
    if resolution not in ("360p", "720p", "1080p", "4k"):
        resolution = "720p"

    mode = mode_override or shot.recommended_flow_mode
    timeout_ms = 900_000 if resolution == "4k" else 600_000
    client = _make_client(api_key=api_key, timeout_ms=timeout_ms)

    input_parts: List[dict] = []
    img_roles: List[str] = []

    def _upload_img(rel_path: Optional[str], label: str) -> None:
        if not rel_path or len(img_roles) >= 6:
            return
        abs_p = project_dir / rel_path
        if not abs_p.exists():
            return
        uri, mime = _upload_and_wait(client, abs_p, strip_audio=False)
        input_parts.append({"type": "image", "uri": uri, "mime_type": mime})
        img_roles.append(f"Reference image {len(img_roles) + 1}: {label}")

    dur_sec = int(max(3, min(15, round(shot.recommended_flow_duration or shot.duration_sec))))
    has_orig_clip = bool(shot.clip_path and (project_dir / shot.clip_path).exists())
    has_edited_start = bool(shot.edited_start_frame_path and (project_dir / shot.edited_start_frame_path).exists())
    has_edited_end = bool(shot.edited_end_frame_path and (project_dir / shot.edited_end_frame_path).exists())

    if mode == "frames_to_video" and has_edited_start:
        # First frame (and optional last frame) interpolation
        _upload_img(shot.edited_start_frame_path, "exact starting frame")
        if has_edited_end:
            _upload_img(shot.edited_end_frame_path, "exact final frame")
            dur_sec = min(10, dur_sec)  # Omni 1.2 Flash two-frame cap = 10s
        _upload_img(project.assets.garment_front_path, "garment front detail reference")
        _upload_img(project.assets.garment_back_path, "garment back detail reference")

        if has_edited_end:
            frame_bind = "Use the first image as the starting frame and the second image as the final frame."
        else:
            frame_bind = "Use the first image as the starting frame."
        prompt_text = (
            f"{frame_bind} Single continuous unbroken shot, no scene cuts. "
            f"Camera movement: {shot.camera.motion_prompt_en}. "
            f"{shot.flow_prompt_en} No dialogue, no background music."
        )
    elif mode == "omni_v2v" and has_orig_clip:
        # Video editing with up to 6 reference images (strictly locks original motion & camera trajectory!)
        _upload_img(shot.edited_start_frame_path, "target edited look (new model, outfit, and background matching frame 1)")
        _upload_img(project.assets.model_image_path, "target model face & identity")
        _upload_img(project.assets.garment_front_path, "target garment front view")
        _upload_img(project.assets.garment_back_path, "target garment back view")
        _upload_img(project.assets.background_image_path, "target background setting")

        vid_uri, vid_mime = _upload_and_wait(client, project_dir / shot.clip_path, strip_audio=True)
        input_parts.append({"type": "video", "uri": vid_uri, "mime_type": vid_mime})

        roles_str = " ".join(img_roles)
        prompt_text = (
            f"Edit this uploaded video in a single unbroken continuous shot with no added cuts. "
            f"Keep the EXACT original camera movement ({shot.camera.motion_prompt_en}), body motion timing, framing, and pacing. "
            f"Replace the person, outfit/product, and background environment to match the uploaded reference images ({roles_str}). "
            f"Preserve every detail of the garment ({project.assets.garment_desc}) consistently on every frame with natural cloth physics and realistic lighting. "
            f"No dialogue, no background music."
        )
    else:
        # Ingredients / R2V mode (image refs + optional reference video)
        _upload_img(shot.edited_start_frame_path, "anchor visual look")
        _upload_img(project.assets.model_image_path, "target model")
        _upload_img(project.assets.garment_front_path, "target garment front")
        _upload_img(project.assets.garment_back_path, "target garment back")
        _upload_img(project.assets.background_image_path, "target background")
        if has_orig_clip:
            vid_uri, vid_mime = _upload_and_wait(client, project_dir / shot.clip_path, strip_audio=True)
            input_parts.append({"type": "video", "uri": vid_uri, "mime_type": vid_mime})

        roles_str = " ".join(img_roles)
        prompt_text = (
            f"Single continuous unbroken shot, no scene cuts. Use the reference video strictly for camera movement "
            f"({shot.camera.motion_prompt_en}) and body choreography, while rendering the character, outfit, and setting "
            f"from the reference images ({roles_str}). {shot.flow_prompt_en} No dialogue, no background music."
        )

    input_parts.append({"type": "text", "text": prompt_text})

    video_fmt = {
        "type": "video",
        "delivery": "uri",
        "aspect_ratio": project.assets.aspect_ratio if project.assets.aspect_ratio in ("9:16", "16:9") else "9:16",
        "duration": f"{dur_sec}s",
        "resolution": resolution,
    }

    try:
        interaction = client.interactions.create(
            model=video_model,
            input=input_parts,
            response_format=video_fmt,
        )
    except Exception as e:
        raise RuntimeError(f"Gemini Omni 1.2 Flash 视频生成失败: {sanitize_error(e)}")

    out_vid = getattr(interaction, "output_video", None)
    if not out_vid or not getattr(out_vid, "uri", None):
        raise RuntimeError(
            "Omni 1.2 Flash 返回了空视频输出（可能是所处地区限制视频编辑上传，或触发内容安全过滤；可切换为 Frames 首尾帧模式重试）。"
        )

    out_rel = f"flow_outputs/{shot.shot_id}_flow.mp4"
    out_abs = project_dir / out_rel
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    video_bytes = client.files.download(file=out_vid.uri)
    out_abs.write_bytes(video_bytes)
    return out_rel


# ─────────────────────────── Step 4A: Multimodal VLM Semantic QA Hook ───────────────────────────

def run_gemini_vlm_qa(
    project: ProjectData,
    shot: ShotInfo,
    project_dir: Path,
    api_key: Optional[str] = None,
) -> Optional[str]:
    """Use `gemini-4-hydrogen` to inspect garment, face, and background fidelity on generated frames."""
    key = get_api_key(api_key)
    if not key or not shot.generated_clip_path:
        return None
    gen_abs = project_dir / shot.generated_clip_path
    if not gen_abs.exists():
        return None

    cap = cv2.VideoCapture(str(gen_abs))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1)
    sample_b64s: List[str] = []
    for idx in sorted({0, max(0, total // 2)}):
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, fr = cap.read()
        if ok and fr is not None:
            ok2, buf = cv2.imencode(".jpg", fr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if ok2:
                sample_b64s.append(base64.b64encode(buf.tobytes()).decode("utf-8"))
    cap.release()
    if not sample_b64s:
        return None

    client = _make_client(api_key=key, timeout_ms=60_000)
    parts: List[dict] = []
    if project.assets.garment_front_path and (project_dir / project.assets.garment_front_path).exists():
        p = project_dir / project.assets.garment_front_path
        parts.append({"type": "image", "data": base64.b64encode(p.read_bytes()).decode("utf-8"), "mime_type": _detect_mime(p)})
    if shot.edited_start_frame_path and (project_dir / shot.edited_start_frame_path).exists():
        p = project_dir / shot.edited_start_frame_path
        parts.append({"type": "image", "data": base64.b64encode(p.read_bytes()).decode("utf-8"), "mime_type": _detect_mime(p)})
    for b64 in sample_b64s:
        parts.append({"type": "image", "data": b64, "mime_type": "image/jpeg"})

    parts.append({
        "type": "text",
        "text": (
            "你是电商穿搭AI视频质检专家。前面是目标商品/锚点参考图，后面两张是生成视频的首帧与中帧。"
            "请用 2 句简短中文直接指出：1) 衣服版型、颜色、细节与人物脸部是否一致无变形；2) 如有穿帮给出具体修改建议。"
        ),
    })

    try:
        res = client.interactions.create(model=DEFAULT_QA_VLM_MODEL, input=parts)
        return (res.output_text or "").strip()[:300]
    except Exception as e:
        return f"VLM 质检跳过: {sanitize_error(e)}"

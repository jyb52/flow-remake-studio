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


DEFAULT_VLM_FAST_MODEL = "gemini-3.5-flash"


def _is_zero_quota_error(err: object) -> bool:
    """Detect Free-Tier / limit:0 quota errors that must fail fast instead of retrying for 10 minutes."""
    msg = str(err or "").lower()
    return any(
        tok in msg
        for tok in (
            "limit: 0",
            "free tier",
            "exceeded your current quota",
            "check your plan and billing",
        )
    )


def _format_quota_guidance(task_label: str) -> str:
    return (
        f"{task_label}触发免费层配额限制（HTTP 429: Free Tier limit=0）。"
        f"解决方案：① 前往 https://aistudio.google.com/rate-limit 为该 API Key 绑定结算升级到 Paid Tier；"
        f"或 ② 直接免费使用本工具的「VLM 视觉反推提示词」+「VLM 质检」+「导出 Google Flow 任务包」去 flow.google.com 生成视频！"
    )


def _make_client(api_key: Optional[str] = None, api_version: Optional[str] = None, timeout_ms: int = 300_000) -> genai.Client:
    key = get_api_key(api_key)
    if not key:
        raise RuntimeError("未配置 GEMINI_API_KEY。请在右上角「API 设置」或环境变量中配置 Gemini API 密钥。")
    http_opts: dict = {
        "timeout": timeout_ms,
        # Disable SDK silent 10-minute backoff loops on 429 limit:0; retries are managed explicitly below.
        "retry_options": types.HttpRetryOptions(attempts=1),
    }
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


def _call_interaction_with_retry(
    client: genai.Client,
    kwargs: dict,
    fallback_models: Optional[List[str]] = None,
    max_retries: int = 2,
    task_label: str = "Gemini API 调用",
):
    """Call `client.interactions.create` with fast-fail on limit:0 quota errors and retry on transient 503."""
    models_to_try = [kwargs["model"]] + [m for m in (fallback_models or []) if m != kwargs["model"]]
    last_err: Optional[Exception] = None

    for model_name in models_to_try:
        call_kwargs = dict(kwargs)
        call_kwargs["model"] = model_name
        # Strip Nano Banana 3-only v1beta fields if falling back to 2.1
        if model_name != "gemini-nano-banana-3":
            gen_cfg = call_kwargs.get("generation_config")
            if isinstance(gen_cfg, dict) and "thinking_level" in gen_cfg:
                call_kwargs.pop("generation_config", None)
            rf = call_kwargs.get("response_format")
            if isinstance(rf, dict) and "mime_type" in rf:
                rf = dict(rf)
                rf.pop("mime_type", None)
                call_kwargs["response_format"] = rf

        for attempt in range(max_retries):
            try:
                return client.interactions.create(**call_kwargs)
            except Exception as e:
                last_err = e
                if _is_zero_quota_error(e):
                    # Never waste minutes retrying a hard limit:0 quota wall; try fallback model only if different
                    break
                msg = str(e).lower()
                is_transient = any(tok in msg for tok in ("503", "service_unavailable", "high demand", "overloaded", "timeout"))
                if is_transient and attempt < max_retries - 1:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                if is_transient:
                    break  # try next fallback model
                raise

    if last_err and _is_zero_quota_error(last_err):
        raise RuntimeError(_format_quota_guidance(task_label))
    raise last_err if last_err else RuntimeError(f"{task_label}失败")


def probe_gemini_capabilities(api_key: Optional[str] = None) -> dict:
    """Fast (~1-3s) probe of API key validity and Free-Tier vs Paid-Tier media capabilities."""
    key = get_api_key(api_key)
    if not key:
        return {
            "configured": False,
            "key_valid": False,
            "vlm_ready": False,
            "media_gen_ready": False,
            "tier_hint": "unconfigured",
            "message": "尚未配置 Gemini API Key",
        }

    vlm_ready = False
    media_gen_ready = False
    vlm_err = ""
    media_err = ""

    # 1. Check lightweight VLM/text capability (works on Free Tier)
    try:
        c_vlm = _make_client(api_key=key, timeout_ms=20_000)
        res = c_vlm.interactions.create(
            model="gemini-3.5-flash-lite",
            input="OK",
        )
        vlm_ready = bool(getattr(res, "output_text", None) is not None)
    except Exception as e:
        vlm_err = sanitize_error(e)

    # 2. Check Paid-Tier media quota quickly (0.2s fast-fail if limit:0 Free Tier)
    try:
        import httpx

        r = httpx.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={
                "model": DEFAULT_IMAGE_MODEL,
                "input": [{"type": "text", "text": "a white dot"}],
                "response_modalities": ["image"],
                "response_format": {"type": "image", "aspect_ratio": "1:1", "image_size": "1K", "mime_type": "image/png"},
            },
            timeout=15.0,
        )
        if r.status_code == 200:
            media_gen_ready = True
        elif r.status_code == 429 and _is_zero_quota_error(r.text):
            media_gen_ready = False
            media_err = "Free Tier (limit: 0)"
        else:
            media_err = sanitize_error(f"HTTP {r.status_code}: {r.text[:160]}")
    except Exception as e:
        media_err = sanitize_error(e)

    if vlm_ready and media_gen_ready:
        tier_hint = "paid_full"
        msg = "✅ 已解锁全功能（VLM 智能拆镜/质检 + Nano Banana 3 改帧 + Omni 1.2 Flash 视频生成）"
    elif vlm_ready:
        tier_hint = "free_vlm_only"
        msg = "⚡ 免费层已连接：VLM 视觉反推分镜动作 + VLM 穿搭质检可用；图片/视频 API 为 Free Tier (limit:0)，可免费导出任务包去 flow.google.com 生成，或在 AI Studio 升级 Paid Tier"
    else:
        tier_hint = "invalid"
        msg = f"❌ API Key 验证失败：{vlm_err or media_err}"

    return {
        "configured": True,
        "key_valid": vlm_ready or media_gen_ready,
        "vlm_ready": vlm_ready,
        "media_gen_ready": media_gen_ready,
        "tier_hint": tier_hint,
        "message": msg,
    }


def enrich_shot_prompts_with_vlm(
    project: ProjectData,
    project_dir: Path,
    api_key: Optional[str] = None,
) -> int:
    """
    Use `gemini-3.5-flash` (works on Free Tier!) to visually inspect each shot's start/mid/end frames
    and inject exact framing, pose, hand gesture, and camera choreography into Step 2 & Step 3 prompts.
    Returns number of enriched shots.
    """
    from .step2_prompts import build_prompts_for_shot

    client = _make_client(api_key=api_key, timeout_ms=45_000)
    enriched = 0
    total = len(project.shots)

    for shot in project.shots:
        parts: List[dict] = []
        for attr in ("start_frame_path", "mid_frame_path", "end_frame_path"):
            rel = getattr(shot, attr, None)
            if rel and (project_dir / rel).exists():
                img = cv2.imread(str(project_dir / rel))
                if img is not None:
                    h, w = img.shape[:2]
                    scale = min(1.0, 512.0 / max(h, w))
                    if scale < 1.0:
                        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
                    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
                    if ok:
                        parts.append({"type": "image", "data": base64.b64encode(buf.tobytes()).decode("utf-8"), "mime_type": "image/jpeg"})
        if not parts:
            continue

        parts.append({
            "type": "text",
            "text": (
                f"You are a commercial fashion video director analyzing Shot {shot.index}/{total} ({shot.duration_sec:.1f}s). "
                f"Optical flow classified the camera as '{shot.camera.motion_type}' ({shot.camera.motion_prompt_en}). "
                "The images above are the shot's START, MIDDLE, and END frames in chronological order.\n"
                "Return strictly a JSON object with 2 keys (no markdown fences):\n"
                "1. \"note_zh\": 1 concise Chinese sentence describing ONLY framing (全景/中景/特写), body pose, hand gestures, and motion progression (DO NOT mention original clothing or original background).\n"
                "2. \"choreography_en\": 1-2 crisp English sentences describing exact camera framing, body posture from start to end, limb/hand gestures, head turn, and walking/spinning direction (do NOT describe the old clothes or old background — only pose, framing, and motion choreography)."
            ),
        })

        try:
            res = _call_interaction_with_retry(
                client,
                {"model": DEFAULT_VLM_FAST_MODEL, "input": parts},
                fallback_models=["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
                max_retries=2,
                task_label="VLM 分镜动作反推",
            )
            raw = (getattr(res, "output_text", None) or "").strip()
            raw_clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
            import json as _json

            parsed = _json.loads(raw_clean)
            note_zh = str(parsed.get("note_zh") or "").strip()
            choreo_en = str(parsed.get("choreography_en") or "").strip()
            if note_zh:
                shot.shot_note_zh = note_zh[:220]
            build_prompts_for_shot(shot, project.assets, total)
            if choreo_en:
                shot.keyframe_prompt_en = f"{shot.keyframe_prompt_en} Exact opening framing & pose: {choreo_en}"
                shot.flow_prompt_en = f"{shot.flow_prompt_en} Exact shot choreography: {choreo_en}"
            enriched += 1
        except Exception:
            # Non-fatal per shot: keep deterministic optical-flow prompt
            continue

    return enriched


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

    # Cross-shot visual consistency lock: for Shot 2+, include Shot 1's edited anchor if available
    prev_anchor = next(
        (s.edited_start_frame_path for s in project.shots if s.index < shot.index and s.edited_start_frame_path),
        None,
    )
    if prev_anchor and prev_anchor != src_frame_rel:
        _add_image(
            prev_anchor,
            "Previously edited keyframe from Shot 1 (MATCH exact lighting temperature, skin tone, coat color shade, and iPhone photo look for cross-shot continuity)",
        )

    binding_text = "\n".join(role_descriptions)
    prompt = (
        f"Reference image roles:\n{binding_text}\n\n"
        f"Task: {shot.keyframe_prompt_en}\n"
        f"CRITICAL RULES:\n"
        f"1. Keep ONLY the exact pose, body scale, hand/finger position, head orientation, framing scale, and camera angle from Image 1.\n"
        f"2. DO NOT retain the original person's face, facial features, or hairstyle from Image 1 — 100% replace the face, hair, and identity using the Target Model reference; dress them in the EXACT garment/product from the garment reference (do NOT change button count, collar shape, belt buckle, plaid lining, fabric color, or logos).\n"
        f"3. Replace the entire background using the background reference image, adapting its focal-length zoom scale and natural depth-of-field bokeh to match Image 1's shot framing (zoom in & softly blur background for medium/close-up shots — NEVER paste an unscaled wide background behind a close-up). Match the background's EXACT natural lighting direction, color temperature, slight smartphone grain, and realistic cast shadows so there is zero cut-out look."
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
        interaction = _call_interaction_with_retry(
            client,
            kwargs,
            fallback_models=["gemini-nano-banana-2.1"],
            max_retries=2,
            task_label="Nano Banana 改帧",
        )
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
        1:1 camera movement & body timing! Automatically falls back to `frames_to_video` if a region
        blocks uploaded video editing and an edited start frame exists.
      - `frames_to_video`: Uploads edited start frame (+ optional edited end frame, capped at 10s).
      - `ingredients`: Reference-to-video using uploaded asset images + optional short reference video.
    """
    if resolution not in ("360p", "720p", "1080p", "4k"):
        resolution = "720p"

    mode = mode_override or shot.recommended_flow_mode
    timeout_ms = 900_000 if resolution == "4k" else 600_000
    client = _make_client(api_key=api_key, timeout_ms=timeout_ms)

    dur_sec = int(max(3, min(15, round(shot.recommended_flow_duration or shot.duration_sec))))
    has_orig_clip = bool(shot.clip_path and (project_dir / shot.clip_path).exists())
    has_edited_start = bool(shot.edited_start_frame_path and (project_dir / shot.edited_start_frame_path).exists())
    has_edited_end = bool(shot.edited_end_frame_path and (project_dir / shot.edited_end_frame_path).exists())

    def _run_mode(active_mode: str):
        input_parts: List[dict] = []
        img_roles: List[str] = []
        active_dur = dur_sec

        def _upload_img(rel_path: Optional[str], label: str) -> None:
            if not rel_path or len(img_roles) >= 6:
                return
            abs_p = project_dir / rel_path
            if not abs_p.exists():
                return
            uri, mime = _upload_and_wait(client, abs_p, strip_audio=False)
            input_parts.append({"type": "image", "uri": uri, "mime_type": mime})
            img_roles.append(f"Reference image {len(img_roles) + 1}: {label}")

        if active_mode == "frames_to_video" and has_edited_start:
            _upload_img(shot.edited_start_frame_path, "exact starting frame")
            if has_edited_end:
                _upload_img(shot.edited_end_frame_path, "exact final frame")
                active_dur = min(10, active_dur)  # Omni 1.2 Flash two-frame cap = 10s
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
        elif active_mode == "omni_v2v" and has_orig_clip:
            # Strict 1:1 In-Place Video Editing: upload ONLY edited_start_frame (+ optional garment_back)
            # alongside the exact-integer silent flow_input_clip so Omni 1.2 Flash pixel-locks the source motion!
            if has_edited_start:
                _upload_img(shot.edited_start_frame_path, "exact target appearance (new model, outfit, and background matching frame 1)")
                _upload_img(project.assets.garment_back_path, "garment back view if subject turns away")
            else:
                _upload_img(project.assets.model_image_path, "target model face & identity")
                _upload_img(project.assets.garment_front_path, "target garment front view")
                _upload_img(project.assets.garment_back_path, "target garment back view")
                _upload_img(project.assets.background_image_path, "target background setting")

            src_vid_rel = shot.flow_input_clip_path if (shot.flow_input_clip_path and (project_dir / shot.flow_input_clip_path).exists()) else shot.clip_path
            vid_uri, vid_mime = _upload_and_wait(client, project_dir / src_vid_rel, strip_audio=True)
            input_parts.append({"type": "video", "uri": vid_uri, "mime_type": vid_mime})

            prompt_text = (
                f"Edit this uploaded video in place: replace ONLY the person, clothing, and background to match the uploaded reference image(s). "
                f"Keep the exact garment details ({project.assets.garment_desc}) consistent on every frame. "
                f"Do NOT invent new movements or re-time the clip — preserve the EXACT frame-by-frame body pose, limb positions, "
                f"hand gestures, walking cadence, camera trajectory, zoom speed, and framing of the original video in a single unbroken shot with zero cuts. "
                f"Keep everything else the same. No dialogue, no background music."
            )
        else:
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
            "duration": f"{active_dur}s",
            "resolution": resolution,
        }

        return _call_interaction_with_retry(
            client,
            {
                "model": video_model,
                "input": input_parts,
                "response_format": video_fmt,
            },
            fallback_models=None,
            max_retries=2,
            task_label="Gemini Omni 1.2 Flash 视频生成",
        )

    try:
        interaction = _run_mode(mode)
    except Exception as e:
        raise RuntimeError(f"Gemini Omni 1.2 Flash 视频生成失败: {sanitize_error(e)}")

    out_vid = getattr(interaction, "output_video", None)
    # Regional restriction resilience: if omni_v2v returns empty output_video, auto-fallback to frames_to_video
    if (not out_vid or not getattr(out_vid, "uri", None)) and mode == "omni_v2v" and has_edited_start:
        try:
            interaction = _run_mode("frames_to_video")
            out_vid = getattr(interaction, "output_video", None)
        except Exception as e:
            raise RuntimeError(f"Omni V2V 空输出后自动切换 Frames 模式仍失败: {sanitize_error(e)}")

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
    """Use `gemini-3.5-flash` (Free & Paid Tier) to inspect start/mid/end garment, face, and background fidelity."""
    key = get_api_key(api_key)
    if not key or not shot.generated_clip_path:
        return None
    gen_abs = project_dir / shot.generated_clip_path
    if not gen_abs.exists():
        return None

    cap = cv2.VideoCapture(str(gen_abs))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1)
    sample_b64s: List[str] = []
    for idx in sorted({0, max(0, total // 2), max(0, total - 2)}):
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, fr = cap.read()
        if ok and fr is not None:
            h, w = fr.shape[:2]
            scale = min(1.0, 512.0 / max(h, w))
            if scale < 1.0:
                fr = cv2.resize(fr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            ok2, buf = cv2.imencode(".jpg", fr, [int(cv2.IMWRITE_JPEG_QUALITY), 84])
            if ok2:
                sample_b64s.append(base64.b64encode(buf.tobytes()).decode("utf-8"))
    cap.release()
    if not sample_b64s:
        return None

    client = _make_client(api_key=key, timeout_ms=45_000)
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
            "你是电商穿搭AI视频质检专家。前面是目标商品/锚点参考图，后面是生成视频的首帧、中帧、尾帧。"
            "请用 2 句简短中文直接指出：1) 衣服版型/纽扣/颜色/格纹领与人物脸部是否全程一致、背景光影是否自然融合无抠图感；"
            "2) 如有穿帮或闪烁给出具体可执行的修改建议。"
        ),
    })

    try:
        res = _call_interaction_with_retry(
            client,
            {"model": DEFAULT_VLM_FAST_MODEL, "input": parts},
            fallback_models=["gemini-3.5-flash-lite", DEFAULT_QA_VLM_MODEL, "gemini-3.1-flash-lite"],
            max_retries=2,
            task_label="VLM 视觉质检",
        )
        return (res.output_text or "").strip()[:320]
    except Exception as e:
        return f"VLM 质检跳过: {sanitize_error(e)}"


# ─────────────────────────── v2.0: 4-Part Video Breakdown & Multi-Outfit Recombination ───────────────────────────

def analyze_and_recombine_structured_script(
    project: ProjectData,
    project_dir: Path,
    api_key: Optional[str] = None,
) -> dict:
    """
    Replicates the infinite-canvas 4-part structured breakdown + prompt recombination workflow using
    Free-Tier-friendly `gemini-3.5-flash`:
      1. Reads representative keyframes of every shot from the source video + every uploaded OutfitLook's
         try-on photo & clean background photo.
      2. Produces the exact 4-part script (`【一、视频和摘要】` / `【二、全局设定】` / `【三、分场景设定】` / `【四、分镜生成稿】`)
         already recombined with the user's new model, outfits, accessories, and clean backgrounds while keeping
         the original second-by-second choreography, hand gestures, facial expressions, and transitions intact.
      3. Extracts concise per-shot action notes & Depth-Lock prompts for Google Flow Omni 1.2 Flash.
      4. Falls back cleanly to deterministic structured breakdown if Gemini API is unavailable.
    """
    from .identity_and_looks import (
        build_deterministic_structured_breakdown,
        build_shot_depth_prompts,
        resolve_shot_look,
    )

    if not project.shots:
        raise ValueError("请先在第 1 步完成原视频拆镜分析")

    key = get_api_key(api_key)
    if not key:
        raw_txt, recomb_txt = build_deterministic_structured_breakdown(project, project_dir)
        project.structured_breakdown_raw = raw_txt
        project.structured_breakdown_recombined = recomb_txt
        for s in project.shots:
            s.flow_depth_prompt_en, s.flow_depth_prompt_zh = build_shot_depth_prompts(project, s, project_dir)
        return {"engine": "offline_template", "recombined_script": recomb_txt, "shots_updated": len(project.shots)}

    def _encode_thumb(path: Path, max_side: int = 448) -> Optional[dict]:
        if not path.exists():
            return None
        im = cv2.imread(str(path))
        if im is None:
            return None
        h, w = im.shape[:2]
        scale = min(1.0, float(max_side) / max(1, h, w))
        if scale < 1.0:
            im = cv2.resize(im, (max(32, int(w * scale)), max(32, int(h * scale))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", im, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        if not ok:
            return None
        return {"type": "image", "data": base64.b64encode(buf.tobytes()).decode("utf-8"), "mime_type": "image/jpeg"}

    parts: List[dict] = []
    # Attach start & end keyframes of up to 8 shots so VLM sees exact dance moves, gestures, and rhythm
    shot_lines: List[str] = []
    for s in project.shots[:8]:
        res = resolve_shot_look(project, s)
        for role_label, rel in [("首帧", s.start_frame_path), ("中帧", s.mid_frame_path)]:
            if rel:
                thumb = _encode_thumb(project_dir / rel, max_side=384)
                if thumb:
                    parts.append({"type": "text", "text": f"[原视频 {s.shot_id} {role_label} ({s.start_sec:.1f}s-{s.end_sec:.1f}s)]"})
                    parts.append(thumb)
        trans_zh = s.transition_out.label_zh if s.transition_out else "结尾定格"
        shot_lines.append(
            f"- {s.shot_id} ({s.start_sec:.1f}s-{s.end_sec:.1f}s, {s.duration_sec:.1f}s, 运镜={s.camera.motion_label_zh}, "
            f"转场={trans_zh}) -> 目标穿搭=「{res['look_name']}」({res['garment_desc']}) / 目标背景=「{res['bg_desc']}」"
        )

    # Attach uploaded try-on / garment & background references so VLM accurately describes every detail (buttons, collar, bag, shoes, snow/room)
    if project.looks:
        for lk in project.looks[:6]:
            ref_img = lk.tryon_image_path or lk.garment_image_path
            if ref_img:
                thumb = _encode_thumb(project_dir / ref_img, max_side=448)
                if thumb:
                    parts.append({"type": "text", "text": f"[新穿搭参考 {lk.look_id} ({lk.name})]"})
                    parts.append(thumb)
            if lk.background_image_path:
                thumb = _encode_thumb(project_dir / lk.background_image_path, max_side=448)
                if thumb:
                    parts.append({"type": "text", "text": f"[新干净背景 {lk.look_id} ({lk.name})]"})
                    parts.append(thumb)
    else:
        for lbl, rel in [("新模特图", project.assets.model_image_path), ("新服装图", project.assets.garment_front_path), ("新背景图", project.assets.background_image_path)]:
            if rel:
                thumb = _encode_thumb(project_dir / rel, max_side=448)
                if thumb:
                    parts.append({"type": "text", "text": f"[{lbl}]"})
                    parts.append(thumb)

    instruction = (
        "你是顶级爆款女装/穿搭 AI 视频分镜导演。上面给你提供了：\n"
        "1) 参考原视频每个镜头的首帧/中帧（用于看清原片的精确手势、肢体舞步、表情、头身倾斜与景别）；\n"
        "2) 用户上传的新模特/多套白底上身试穿效果图与干净实景背景图。\n\n"
        "镜头与穿搭映射表：\n" + "\n".join(shot_lines) + "\n\n"
        "请严格按照以下格式完成「视频拆解 + 提示词重组」，直接输出一个 JSON 对象（不要用 markdown 代码块包裹）：\n"
        "{\n"
        '  "recombined_script": "完整的中文四段式重组脚本，必须严格包含四个标题：【一、视频和摘要】、【二、全局设定】（含【角色固定锚点】【服装造型锚点】【场景固定锚点】【视觉风格锚点】【声音锚点】）、【三、分场景设定】、【四、分镜生成稿】（逐镜按秒拆解动作、手势、表情、机位、光影、转场与一致性约束；所有服装细节、配饰、鞋包与场景均已100%替换为上面新素材里的真实细节，而肢体动作与节奏100%保留原视频）",\n'
        '  "shots": [\n'
        '    {"shot_id": "shot_01", "choreo_zh": "20-45字精准中文逐秒动作/手势/表情描述", "choreo_en": "concise English second-by-second body choreography, hand gesture, and expression cue for Google Flow Omni 1.2 Flash", "segment_zh": "该镜头在【四、分镜生成稿】里的完整中文段落"}\n'
        "  ]\n"
        "}"
    )
    parts.append({"type": "text", "text": instruction})

    client = _make_client(api_key=key, timeout_ms=90_000)
    try:
        res = _call_interaction_with_retry(
            client,
            {"model": DEFAULT_VLM_FAST_MODEL, "input": parts},
            fallback_models=["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
            max_retries=2,
            task_label="4段式视频解析与提示词重组",
        )
        raw_out = (res.output_text or "").strip()
        # Strip accidental code fences
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_out, flags=re.S).strip()
        import json as _json
        data = _json.loads(cleaned)
        recomb_script = str(data.get("recombined_script") or "").strip()
        shot_items = {str(it.get("shot_id")): it for it in (data.get("shots") or []) if isinstance(it, dict)}

        if recomb_script:
            project.structured_breakdown_recombined = recomb_script
            if not project.structured_breakdown_raw:
                project.structured_breakdown_raw = recomb_script

        updated = 0
        for s in project.shots:
            info = shot_items.get(s.shot_id)
            if info:
                if info.get("choreo_zh"):
                    s.shot_note_zh = str(info["choreo_zh"]).strip()[:180]
                if info.get("segment_zh"):
                    s.breakdown_segment_zh = str(info["segment_zh"]).strip()
                updated += 1
            d_en, d_zh = build_shot_depth_prompts(project, s, project_dir)
            if info and info.get("choreo_en"):
                d_en = d_en.replace("No dialogue, no background music.", f"Second-by-second choreography: {str(info['choreo_en']).strip()}. No dialogue, no background music.")
            s.flow_depth_prompt_en = d_en
            s.flow_depth_prompt_zh = d_zh

        return {
            "engine": DEFAULT_VLM_FAST_MODEL,
            "recombined_script": project.structured_breakdown_recombined,
            "shots_updated": updated,
        }
    except Exception as e:
        raw_txt, recomb_txt = build_deterministic_structured_breakdown(project, project_dir)
        project.structured_breakdown_raw = raw_txt
        project.structured_breakdown_recombined = recomb_txt
        for s in project.shots:
            s.flow_depth_prompt_en, s.flow_depth_prompt_zh = build_shot_depth_prompts(project, s, project_dir)
        return {
            "engine": "offline_template",
            "warning": sanitize_error(e),
            "recombined_script": recomb_txt,
            "shots_updated": len(project.shots),
        }


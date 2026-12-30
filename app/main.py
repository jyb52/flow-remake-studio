from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .models import (
    AnalyzeRequest,
    OutfitLook,
    ProjectData,
    RenderSettings,
    TransitionInfo,
    UpdateAssetsRequest,
    UpdateShotRequest,
)
from .pipeline.depth_extractor import generate_project_depth_videos
from .pipeline.gemini_engine import (
    DEFAULT_IMAGE_MODEL,
    DEFAULT_VIDEO_MODEL,
    analyze_and_recombine_structured_script,
    enrich_shot_prompts_with_vlm,
    generate_edited_keyframe_via_api,
    generate_shot_video_via_api,
    get_api_key,
    probe_gemini_capabilities,
    run_gemini_vlm_qa,
    sanitize_error,
    set_runtime_api_key,
)
from .pipeline.hualun_flow_engine import (
    edit_keyframe_via_hualun,
    generate_identity_sheet_via_hualun,
    generate_look_tryon_via_hualun,
    generate_shot_video_via_hualun,
    get_hualun_status,
)
from .pipeline.identity_and_looks import build_identity_board
from .pipeline.step1_analyzer import TRANSITION_LABELS, analyze_video_step1
from .pipeline.step2_prompts import export_flow_task_pack, generate_all_prompts
from .pipeline.step4_assembler import assemble_final_video
from .pipeline.step4_qa import evaluate_shot_qa
from .storage import (
    BASE_DIR,
    create_project,
    delete_project,
    get_project_dir,
    list_projects,
    load_project,
    resolve_project_file,
    save_project,
)

app = FastAPI(
    title="Flow Remake Studio — Google Flow 1:1 真人穿搭/带货视频复刻工作台",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_static(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class GeminiConfigRequest(BaseModel):
    api_key: str
    save_to_local_env: bool = False


class ApiEditFrameRequest(BaseModel):
    frame_role: Literal["start", "end"] = "start"
    image_model: str = DEFAULT_IMAGE_MODEL
    image_size: Literal["1K", "2K", "4K"] = "2K"


class ApiGenerateVideoRequest(BaseModel):
    resolution: Literal["360p", "720p", "1080p", "4k"] = "720p"
    mode_override: Optional[Literal["omni_v2v", "frames_to_video", "ingredients"]] = None
    video_model: str = DEFAULT_VIDEO_MODEL
    run_vlm_qa: bool = True


class ApiRunAllRequest(BaseModel):
    image_model: str = DEFAULT_IMAGE_MODEL
    image_size: Literal["1K", "2K", "4K"] = "2K"
    resolution: Literal["360p", "720p", "1080p", "4k"] = "720p"
    mode_override: Optional[Literal["omni_v2v", "frames_to_video", "ingredients"]] = None
    skip_existing_keyframes: bool = True
    skip_existing_videos: bool = True
    run_vlm_qa: bool = True


def _save_upload(upload: UploadFile, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as f:
        shutil.copyfileobj(upload.file, f)


@app.get("/", response_class=HTMLResponse)
def index():
    idx = STATIC_DIR / "index.html"
    if not idx.exists():
        return HTMLResponse("<h1>Flow Remake Studio</h1><p>UI not found.</p>")
    return HTMLResponse(idx.read_text(encoding="utf-8"))


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "Flow Remake Studio",
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "gemini_api_configured": get_api_key() is not None,
    }


# ─────────────────────────── Gemini API Key Config (Session / Local .env) ───────────────────────────

@app.get("/api/gemini/status")
def api_gemini_status():
    key = get_api_key()
    return {
        "configured": key is not None,
        "key_hint": f"{key[:4]}...{key[-4:]}" if key and len(key) >= 10 else None,
        "default_image_model": DEFAULT_IMAGE_MODEL,
        "default_video_model": DEFAULT_VIDEO_MODEL,
    }


@app.post("/api/gemini/config")
def api_gemini_config(req: GeminiConfigRequest):
    cleaned = req.api_key.strip()
    set_runtime_api_key(cleaned)
    if req.save_to_local_env and cleaned:
        env_path = BASE_DIR / ".env"
        env_path.write_text(f"GEMINI_API_KEY={cleaned}\n", encoding="utf-8")
        try:
            env_path.chmod(0o600)
        except OSError:
            pass
    return api_gemini_status()


@app.get("/api/gemini/probe")
def api_gemini_probe():
    return probe_gemini_capabilities()


# ─────────────────────────── Projects CRUD ───────────────────────────

@app.get("/api/projects")
def api_list_projects():
    return [p.model_dump() for p in list_projects()]


@app.post("/api/projects")
def api_create_project(name: str = Form("穿搭带货复刻项目")):
    proj = create_project(name=name.strip() or "穿搭带货复刻项目")
    return proj.model_dump()


@app.get("/api/projects/{project_id}")
def api_get_project(project_id: str):
    try:
        return load_project(project_id).model_dump()
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="项目不存在")


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: str):
    delete_project(project_id)
    return {"deleted": project_id}


@app.get("/api/projects/{project_id}/files/{rel_path:path}")
def api_get_project_file(project_id: str, rel_path: str):
    try:
        target = resolve_project_file(project_id, rel_path)
    except ValueError:
        raise HTTPException(status_code=400, detail="非法文件路径")
    if not target or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(str(target))


# ─────────────────────────── Step 1: Upload & Analyze ───────────────────────────

@app.post("/api/projects/{project_id}/source-video")
def api_upload_source_video(project_id: str, file: UploadFile = File(...)):
    try:
        proj = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="项目不存在")

    pdir = get_project_dir(project_id)
    ext = Path(file.filename or "source.mp4").suffix.lower() or ".mp4"
    rel_path = f"source/original{ext}"
    dest = pdir / rel_path
    _save_upload(file, dest)

    proj.source_video_path = rel_path
    meta, shots = analyze_video_step1(
        dest,
        pdir,
        cut_sensitivity=proj.cut_sensitivity,
        min_shot_sec=proj.min_shot_sec,
    )
    proj.video_meta = meta
    proj.shots = shots
    proj.assets.aspect_ratio = "9:16" if meta.height >= meta.width else "16:9"
    generate_all_prompts(proj)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/analyze")
def api_reanalyze(project_id: str, req: AnalyzeRequest):
    try:
        proj = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="项目不存在")

    if not proj.source_video_path:
        raise HTTPException(status_code=400, detail="请先上传原视频")

    pdir = get_project_dir(project_id)
    video_abs = pdir / proj.source_video_path
    proj.cut_sensitivity = req.cut_sensitivity
    proj.min_shot_sec = req.min_shot_sec

    meta, shots = analyze_video_step1(
        video_abs,
        pdir,
        cut_sensitivity=req.cut_sensitivity,
        min_shot_sec=req.min_shot_sec,
        manual_cut_times=req.manual_cut_times,
    )
    proj.video_meta = meta
    proj.shots = shots
    generate_all_prompts(proj)
    save_project(proj)
    return proj.model_dump()


# ─────────────────────────── Step 2: Replacement Assets & Keyframe Anchors ───────────────────────────

@app.post("/api/projects/{project_id}/assets/upload")
def api_upload_asset(
    project_id: str,
    asset_type: str = Form(...),
    file: UploadFile = File(...),
):
    field_map = {
        "model": "model_image_path",
        "three_view_sheet": "three_view_sheet_path",
        "six_angle_sheet": "six_angle_sheet_path",
        "garment_front": "garment_front_path",
        "garment_back": "garment_back_path",
        "product_detail": "product_detail_path",
        "background": "background_image_path",
    }
    if asset_type not in field_map:
        raise HTTPException(status_code=400, detail=f"不支持的素材类型: {asset_type}")

    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    ext = Path(file.filename or "img.png").suffix.lower() or ".png"
    rel_path = f"assets/{asset_type}{ext}"
    _save_upload(file, pdir / rel_path)
    setattr(proj.assets, field_map[asset_type], rel_path)
    if asset_type in ("model", "three_view_sheet", "six_angle_sheet"):
        build_identity_board(proj, pdir)
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return proj.model_dump()


@app.put("/api/projects/{project_id}/assets")
def api_update_assets(project_id: str, req: UpdateAssetsRequest):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    if req.model_desc is not None:
        proj.assets.model_desc = req.model_desc
    if req.garment_desc is not None:
        proj.assets.garment_desc = req.garment_desc
    if req.background_desc is not None:
        proj.assets.background_desc = req.background_desc
    if req.category is not None:
        proj.assets.category = req.category
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/shots/{shot_id}/edited-frame")
def api_upload_edited_frame(
    project_id: str,
    shot_id: str,
    frame_role: str = Form("start"),
    file: UploadFile = File(...),
):
    proj = load_project(project_id)
    shot = next((s for s in proj.shots if s.shot_id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="镜头不存在")

    pdir = get_project_dir(project_id)
    ext = Path(file.filename or "frame.png").suffix.lower() or ".png"
    role = "end" if frame_role == "end" else "start"
    rel_path = f"edited_frames/{shot_id}_edited_{role}{ext}"
    _save_upload(file, pdir / rel_path)

    if role == "start":
        shot.edited_start_frame_path = rel_path
    else:
        shot.edited_end_frame_path = rel_path

    if shot.generated_clip_path:
        shot.qa = evaluate_shot_qa(proj, shot, pdir)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/shots/{shot_id}/api-edit-frame")
def api_gemini_edit_frame(project_id: str, shot_id: str, req: ApiEditFrameRequest):
    proj = load_project(project_id)
    shot = next((s for s in proj.shots if s.shot_id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="镜头不存在")
    pdir = get_project_dir(project_id)
    try:
        out_rel = generate_edited_keyframe_via_api(
            project=proj,
            shot=shot,
            project_dir=pdir,
            frame_role=req.frame_role,
            image_model=req.image_model,
            image_size=req.image_size,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))

    if req.frame_role == "end":
        shot.edited_end_frame_path = out_rel
    else:
        shot.edited_start_frame_path = out_rel
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/api-edit-all-frames")
def api_gemini_edit_all_frames(project_id: str, req: ApiEditFrameRequest):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    if not proj.shots:
        raise HTTPException(status_code=400, detail="请先完成第 1 步拆镜")
    try:
        for shot in proj.shots:
            out_rel = generate_edited_keyframe_via_api(
                project=proj,
                shot=shot,
                project_dir=pdir,
                frame_role=req.frame_role,
                image_model=req.image_model,
                image_size=req.image_size,
            )
            if req.frame_role == "end":
                shot.edited_end_frame_path = out_rel
            else:
                shot.edited_start_frame_path = out_rel
            save_project(proj)
    except Exception as e:
        save_project(proj)
        raise HTTPException(status_code=502, detail=sanitize_error(e))
    return proj.model_dump()


@app.post("/api/projects/{project_id}/api-vlm-enrich")
def api_vlm_enrich_prompts(project_id: str):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    if not proj.shots:
        raise HTTPException(status_code=400, detail="请先完成第 1 步拆镜")
    try:
        enriched = enrich_shot_prompts_with_vlm(proj, pdir)
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))
    save_project(proj)
    return {"enriched_shots": enriched, "project": proj.model_dump()}


# ─────────────────────────── Step 3: Shot Settings, Flow Task Pack & Generation ───────────────────────────

@app.put("/api/projects/{project_id}/shots/{shot_id}")
def api_update_shot(project_id: str, shot_id: str, req: UpdateShotRequest):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    shot = next((s for s in proj.shots if s.shot_id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="镜头不存在")

    look_changed = False
    if req.look_id is not None:
        new_look = req.look_id.strip() or None
        if new_look != shot.look_id:
            shot.look_id = new_look
            look_changed = True
    if req.shot_note_zh is not None:
        shot.shot_note_zh = req.shot_note_zh
    if req.recommended_flow_model is not None:
        shot.recommended_flow_model = req.recommended_flow_model
    if req.recommended_flow_mode is not None:
        shot.recommended_flow_mode = req.recommended_flow_mode
    if req.recommended_flow_duration is not None:
        shot.recommended_flow_duration = req.recommended_flow_duration
    if look_changed:
        generate_all_prompts(proj, project_dir=pdir)
    if req.keyframe_prompt_en is not None:
        shot.keyframe_prompt_en = req.keyframe_prompt_en
    if req.keyframe_prompt_zh is not None:
        shot.keyframe_prompt_zh = req.keyframe_prompt_zh
    if req.flow_prompt_en is not None:
        shot.flow_prompt_en = req.flow_prompt_en
    if req.flow_prompt_zh is not None:
        shot.flow_prompt_zh = req.flow_prompt_zh
    if req.flow_depth_prompt_en is not None:
        shot.flow_depth_prompt_en = req.flow_depth_prompt_en
    if req.flow_depth_prompt_zh is not None:
        shot.flow_depth_prompt_zh = req.flow_depth_prompt_zh

    if req.transition_type is not None:
        if shot.transition_out is None:
            shot.transition_out = TransitionInfo()
        shot.transition_out.transition_type = req.transition_type
        shot.transition_out.label_zh = TRANSITION_LABELS[req.transition_type]
        shot.transition_out.override_by_user = True
        if req.transition_duration_ms is not None:
            shot.transition_out.duration_ms = req.transition_duration_ms
        elif req.transition_type == "hard_cut":
            shot.transition_out.duration_ms = 0
        elif shot.transition_out.duration_ms == 0:
            shot.transition_out.duration_ms = 240
    elif req.transition_duration_ms is not None and shot.transition_out is not None:
        shot.transition_out.duration_ms = req.transition_duration_ms
        shot.transition_out.override_by_user = True

    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/export-flow-pack")
def api_export_flow_pack(project_id: str):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    generate_all_prompts(proj, project_dir=pdir)
    zip_rel = export_flow_task_pack(proj, pdir)
    proj.task_pack_zip_path = zip_rel
    save_project(proj)
    return {
        "zip_path": zip_rel,
        "download_url": f"/api/projects/{project_id}/files/{zip_rel}",
    }


@app.post("/api/projects/{project_id}/shots/{shot_id}/flow-output")
def api_upload_flow_output(project_id: str, shot_id: str, file: UploadFile = File(...)):
    proj = load_project(project_id)
    shot = next((s for s in proj.shots if s.shot_id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="镜头不存在")

    pdir = get_project_dir(project_id)
    ext = Path(file.filename or "clip.mp4").suffix.lower() or ".mp4"
    rel_path = f"flow_outputs/{shot_id}_flow{ext}"
    _save_upload(file, pdir / rel_path)
    shot.generated_clip_path = rel_path

    vlm_hook = run_gemini_vlm_qa if get_api_key() else None
    shot.qa = evaluate_shot_qa(proj, shot, pdir, vlm_hook=vlm_hook)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/shots/{shot_id}/api-generate-video")
def api_gemini_generate_video(project_id: str, shot_id: str, req: ApiGenerateVideoRequest):
    proj = load_project(project_id)
    shot = next((s for s in proj.shots if s.shot_id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="镜头不存在")
    pdir = get_project_dir(project_id)
    try:
        out_rel = generate_shot_video_via_api(
            project=proj,
            shot=shot,
            project_dir=pdir,
            resolution=req.resolution,
            mode_override=req.mode_override,
            video_model=req.video_model,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))

    shot.generated_clip_path = out_rel
    vlm_hook = run_gemini_vlm_qa if (req.run_vlm_qa and get_api_key()) else None
    shot.qa = evaluate_shot_qa(proj, shot, pdir, vlm_hook=vlm_hook)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/api-run-all")
def api_gemini_run_all(project_id: str, req: ApiRunAllRequest):
    """Full 1-click automation: Step 2 Nano Banana keyframes -> Step 3 Omni 1.2 Flash videos -> Step 4 QA & Assemble."""
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    if not proj.shots:
        raise HTTPException(status_code=400, detail="请先完成第 1 步拆镜")

    try:
        for shot in proj.shots:
            if not (req.skip_existing_keyframes and shot.edited_start_frame_path):
                shot.edited_start_frame_path = generate_edited_keyframe_via_api(
                    project=proj,
                    shot=shot,
                    project_dir=pdir,
                    frame_role="start",
                    image_model=req.image_model,
                    image_size=req.image_size,
                )
                save_project(proj)

            if not (req.skip_existing_videos and shot.generated_clip_path):
                shot.generated_clip_path = generate_shot_video_via_api(
                    project=proj,
                    shot=shot,
                    project_dir=pdir,
                    resolution=req.resolution,
                    mode_override=req.mode_override,
                )
                vlm_hook = run_gemini_vlm_qa if (req.run_vlm_qa and get_api_key()) else None
                shot.qa = evaluate_shot_qa(proj, shot, pdir, vlm_hook=vlm_hook)
                save_project(proj)

        final_rel, sbs_rel = assemble_final_video(proj, pdir, proj.render_settings)
        proj.final_video_path = final_rel
        proj.side_by_side_path = sbs_rel
        save_project(proj)
        return proj.model_dump()
    except Exception as e:
        save_project(proj)
        raise HTTPException(status_code=502, detail=sanitize_error(e))


# ─────────────────────────── Step 4: QA & Final Assembly ───────────────────────────

@app.post("/api/projects/{project_id}/run-qa")
def api_run_all_qa(project_id: str):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    vlm_hook = run_gemini_vlm_qa if get_api_key() else None
    for shot in proj.shots:
        if shot.generated_clip_path:
            shot.qa = evaluate_shot_qa(proj, shot, pdir, vlm_hook=vlm_hook)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/assemble")
def api_assemble(project_id: str, settings: Optional[RenderSettings] = None):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    if settings is not None:
        proj.render_settings = settings

    final_rel, sbs_rel = assemble_final_video(proj, pdir, proj.render_settings)
    proj.final_video_path = final_rel
    proj.side_by_side_path = sbs_rel
    save_project(proj)
    return proj.model_dump()


# ─────────────────────────── Browser Flow Automation (hualun-hajimi-flow) ───────────────────────────

class HualunEditFrameRequest(BaseModel):
    frame_role: Literal["start", "end"] = "start"
    model: str = "Nano Banana 3"
    max_credits: int = 20
    own_media: bool = True
    tab: Optional[str] = None


class HualunGenerateVideoRequest(BaseModel):
    model: str = "Omni 1.2 Flash"
    mode: Literal["ingredients", "frames", "depth"] = "ingredients"
    resolution: Literal["360", "720"] = "360"
    output_resolution: Literal["360", "720", "1080"] = "720"
    max_credits: int = 60
    own_media: bool = True
    use_pass1_only: bool = False
    two_pass: bool = False
    run_vlm_qa: bool = True
    tab: Optional[str] = None


class HualunIdentitySheetRequest(BaseModel):
    sheet_type: Literal["three_view", "six_angle"] = "three_view"
    model: str = "Nano Banana 3"
    max_credits: int = 20
    own_media: bool = True
    tab: Optional[str] = None


class CreateLookRequest(BaseModel):
    name: str = ""
    garment_desc: str = ""
    background_desc: str = ""


class UpdateLookRequest(BaseModel):
    name: Optional[str] = None
    garment_desc: Optional[str] = None
    background_desc: Optional[str] = None
    qa_verified: Optional[bool] = None


class HualunTryOnRequest(BaseModel):
    model: str = "Nano Banana 3"
    max_credits: int = 20
    own_media: bool = True
    tab: Optional[str] = None


class ExtractDepthRequest(BaseModel):
    allow_download: bool = True
    infer_stride: int = 2


@app.get("/api/hualun/status")
def api_hualun_status():
    return get_hualun_status()


@app.post("/api/projects/{project_id}/shots/{shot_id}/hualun-edit-frame")
def api_hualun_edit_frame(project_id: str, shot_id: str, req: HualunEditFrameRequest):
    proj = load_project(project_id)
    shot = next((s for s in proj.shots if s.shot_id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="镜头不存在")
    pdir = get_project_dir(project_id)
    try:
        res = edit_keyframe_via_hualun(
            project=proj,
            shot=shot,
            project_dir=pdir,
            frame_role=req.frame_role,
            model=req.model,
            max_credits=req.max_credits,
            own_media=req.own_media,
            tab=req.tab,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))

    if req.frame_role == "end":
        shot.edited_end_frame_path = res["rel_path"]
    else:
        shot.edited_start_frame_path = res["rel_path"]
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return {"credits": res["credits"], "tab": res["tab"], "project": proj.model_dump()}


@app.post("/api/projects/{project_id}/shots/{shot_id}/hualun-generate-video")
def api_hualun_generate_video(project_id: str, shot_id: str, req: HualunGenerateVideoRequest):
    proj = load_project(project_id)
    shot = next((s for s in proj.shots if s.shot_id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="镜头不存在")
    pdir = get_project_dir(project_id)
    try:
        res = generate_shot_video_via_hualun(
            project=proj,
            shot=shot,
            project_dir=pdir,
            model=req.model,
            mode=req.mode,
            resolution=req.resolution,
            output_resolution=req.output_resolution,
            max_credits=req.max_credits,
            own_media=req.own_media,
            use_pass1_only=req.use_pass1_only,
            two_pass=req.two_pass,
            tab=req.tab,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))

    shot.generated_clip_path = res["rel_path"]
    vlm_hook = run_gemini_vlm_qa if (req.run_vlm_qa and get_api_key()) else None
    shot.qa = evaluate_shot_qa(proj, shot, pdir, vlm_hook=vlm_hook)
    save_project(proj)
    return {"credits": res["credits"], "tab": res["tab"], "mode": res.get("mode", req.mode), "project": proj.model_dump()}


# ─────────────────────────── v2.0 Infinite-Canvas: Identity, Multi-Looks, Depth & 4-Part Script ───────────────────────────

@app.post("/api/projects/{project_id}/identity/hualun-generate")
def api_hualun_identity_sheet(project_id: str, req: HualunIdentitySheetRequest):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    try:
        res = generate_identity_sheet_via_hualun(
            project=proj,
            project_dir=pdir,
            sheet_type=req.sheet_type,
            model=req.model,
            max_credits=req.max_credits,
            own_media=req.own_media,
            tab=req.tab,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return {"credits": res["credits"], "tab": res["tab"], "project": proj.model_dump()}


@app.post("/api/projects/{project_id}/looks")
def api_create_look(project_id: str, req: CreateLookRequest):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    next_idx = len(proj.looks) + 1
    existing_ids = {lk.look_id for lk in proj.looks}
    while f"look_{next_idx:02d}" in existing_ids:
        next_idx += 1
    look_id = f"look_{next_idx:02d}"
    look = OutfitLook(
        look_id=look_id,
        name=req.name.strip() or f"造型 {next_idx}",
        garment_desc=req.garment_desc.strip(),
        background_desc=req.background_desc.strip(),
    )
    proj.looks.append(look)
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return {"look": look.model_dump(), "project": proj.model_dump()}


@app.put("/api/projects/{project_id}/looks/{look_id}")
def api_update_look(project_id: str, look_id: str, req: UpdateLookRequest):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    look = next((lk for lk in proj.looks if lk.look_id == look_id), None)
    if not look:
        raise HTTPException(status_code=404, detail="穿搭造型不存在")
    if req.name is not None:
        look.name = req.name.strip() or look.name
    if req.garment_desc is not None:
        look.garment_desc = req.garment_desc
    if req.background_desc is not None:
        look.background_desc = req.background_desc
    if req.qa_verified is not None:
        look.qa_verified = req.qa_verified
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return proj.model_dump()


@app.delete("/api/projects/{project_id}/looks/{look_id}")
def api_delete_look(project_id: str, look_id: str):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    proj.looks = [lk for lk in proj.looks if lk.look_id != look_id]
    for s in proj.shots:
        if s.look_id == look_id:
            s.look_id = None
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/looks/{look_id}/upload")
def api_upload_look_asset(
    project_id: str,
    look_id: str,
    asset_role: str = Form(...),
    file: UploadFile = File(...),
):
    role_map = {
        "garment": "garment_image_path",
        "background": "background_image_path",
        "tryon": "tryon_image_path",
    }
    if asset_role not in role_map:
        raise HTTPException(status_code=400, detail=f"不支持的造型素材类型: {asset_role}")
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    look = next((lk for lk in proj.looks if lk.look_id == look_id), None)
    if not look:
        raise HTTPException(status_code=404, detail="穿搭造型不存在")
    ext = Path(file.filename or "img.png").suffix.lower() or ".png"
    rel_path = f"looks/{look_id}_{asset_role}{ext}"
    _save_upload(file, pdir / rel_path)
    setattr(look, role_map[asset_role], rel_path)
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return proj.model_dump()


@app.post("/api/projects/{project_id}/looks/{look_id}/hualun-tryon")
def api_hualun_look_tryon(project_id: str, look_id: str, req: HualunTryOnRequest):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    look = next((lk for lk in proj.looks if lk.look_id == look_id), None)
    if not look:
        raise HTTPException(status_code=404, detail="穿搭造型不存在")
    try:
        res = generate_look_tryon_via_hualun(
            project=proj,
            look=look,
            project_dir=pdir,
            model=req.model,
            max_credits=req.max_credits,
            own_media=req.own_media,
            tab=req.tab,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return {"credits": res["credits"], "tab": res["tab"], "project": proj.model_dump()}


@app.post("/api/projects/{project_id}/extract-depth")
def api_extract_depth(project_id: str, req: ExtractDepthRequest = ExtractDepthRequest()):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    try:
        res = generate_project_depth_videos(
            project=proj,
            project_dir=pdir,
            allow_download=req.allow_download,
            infer_stride=req.infer_stride,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=sanitize_error(e))
    generate_all_prompts(proj, project_dir=pdir)
    save_project(proj)
    return {**res, "project": proj.model_dump()}


@app.post("/api/projects/{project_id}/recombine-script")
def api_recombine_script(project_id: str):
    proj = load_project(project_id)
    pdir = get_project_dir(project_id)
    try:
        res = analyze_and_recombine_structured_script(project=proj, project_dir=pdir)
    except Exception as e:
        raise HTTPException(status_code=502, detail=sanitize_error(e))
    save_project(proj)
    return {**res, "project": proj.model_dump()}


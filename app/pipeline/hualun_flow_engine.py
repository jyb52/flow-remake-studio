from __future__ import annotations

"""
Browser-Driven Google Flow Automation Engine powered by vendored `hualun-hajimi-flow` (MIT, AI训练师花伦)
+ Native Windows/macOS/Linux Chrome/Edge CDP Playwright Bridge (`tools/win_cdp_bridge.py`).

Safety guarantees inherited from `hualun-hajimi-flow`:
  1. Never exports cookies or auth tokens; operates strictly through the user's already-logged-in local browser.
  2. Always reads live credit quote (`quote`) before submitting and refuses if `credits > max_credits`.
  3. Serial queue & idempotent request IDs prevent duplicate credit charges on retry/timeout.
  4. Pauses & hands browser to user on login, CAPTCHA, or media-rights confirmation (never bypasses).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import uuid
from pathlib import Path
from typing import Any, List, Optional

from ..models import OutfitLook, ProjectData, ShotInfo
from ..storage import BASE_DIR

HUALUN_SCRIPT = BASE_DIR / "vendor" / "hualun_hajimi_flow" / "hualun_flow.py"
CDP_BRIDGE_SCRIPT = BASE_DIR / "tools" / "win_cdp_bridge.py"
DEFAULT_CDP_URL = os.environ.get("HUALUN_CDP_URL", "http://127.0.0.1:9222").strip()
DEFAULT_STATE_DIR = BASE_DIR / "workspace_projects" / "_hualun_state"


def _cdp_is_alive(cdp_url: str = DEFAULT_CDP_URL) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(f"{cdp_url.rstrip('/')}/json/version", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return True, str(data.get("Browser") or "Chrome/Edge CDP")
    except Exception as e:
        return False, str(e)[:120]


def _playwright_installed() -> bool:
    try:
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False


def _ego_installed() -> bool:
    ego = shutil.which("ego-browser") or str(Path.home() / ".local" / "bin" / "ego-browser")
    return Path(ego).is_file()


def _build_env(cdp_url: str = DEFAULT_CDP_URL, state_dir: Optional[Path] = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["HUALUN_FLOW_STATE"] = str(state_dir or DEFAULT_STATE_DIR)
    env["HUALUN_CDP_URL"] = cdp_url
    # Prefer user's custom HUALUN_FLOW_BROWSER_CMD; otherwise use our native Chrome/Edge CDP bridge
    # whenever CDP is active OR Ego is absent (Windows default!).
    if not env.get("HUALUN_FLOW_BROWSER_CMD"):
        cdp_ok, _ = _cdp_is_alive(cdp_url)
        if cdp_ok or not _ego_installed():
            py_exe = sys.executable
            env["HUALUN_FLOW_BROWSER_CMD"] = f'"{py_exe}" "{CDP_BRIDGE_SCRIPT}"'
    return env


def run_hualun_cli(
    cli_args: List[str],
    cdp_url: str = DEFAULT_CDP_URL,
    timeout: int = 360,
    state_dir: Optional[Path] = None,
) -> Any:
    """Invoke vendored `hualun_flow.py` and parse its JSON response cleanly."""
    if not HUALUN_SCRIPT.exists():
        raise RuntimeError(f"缺少内嵌的 hualun-flow 脚本: {HUALUN_SCRIPT}")

    env = _build_env(cdp_url=cdp_url, state_dir=state_dir)
    cmd = [sys.executable, str(HUALUN_SCRIPT), *cli_args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )
    out_raw = (proc.stdout or "").strip()
    err_raw = (proc.stderr or "").strip()

    parsed: Any = None
    if out_raw:
        try:
            parsed = json.loads(out_raw)
        except json.JSONDecodeError:
            parsed = out_raw

    if proc.returncode != 0:
        raw_msg = str(parsed.get("reason")) if (isinstance(parsed, dict) and parsed.get("reason")) else (err_raw or out_raw)[:400]
        if "prominent person" in raw_msg.lower() or "退还" in raw_msg:
            raise RuntimeError(
                "Google Flow 触发「prominent person（疑似公众人物/名人）」拦截并已自动退费！"
                "排查与解决：① 换一张非明星/非知名网红的原创素人或 AI 模特图重新生成改后首帧；"
                "② 若原抖音视频里的博主脸触发拦截，请点击「🎞️ 浏览器首尾帧模式」（仅传改好首帧/尾帧，不上传原博主视频）！"
            )
        raise RuntimeError(f"hualun-flow 暂停/失败: {raw_msg}")

    if isinstance(parsed, dict) and parsed.get("status") in ("blocked", "failed"):
        reason = str(parsed.get("reason") or "请检查浏览器登录或验证状态")
        if "prominent person" in reason.lower() or "退还" in reason:
            raise RuntimeError(
                "Google Flow 触发「prominent person（疑似公众人物/名人）」拦截并已自动退费！"
                "排查与解决：① 换一张非明星/非知名网红的原创素人或 AI 模特图重新生成改后首帧；"
                "② 若原抖音视频里的博主脸触发拦截，请点击「🎞️ 浏览器首尾帧模式」（仅传改好首帧/尾帧，不上传原博主视频）！"
            )
        label = "失败" if parsed.get("status") == "failed" else "阻塞"
        raise RuntimeError(f"hualun-flow {label}: {reason}")

    return parsed


def get_hualun_status(cdp_url: str = DEFAULT_CDP_URL) -> dict[str, Any]:
    """Check whether local Chrome/Edge CDP (Windows) or Ego browser (macOS/Linux) is ready for Flow automation."""
    cdp_ok, cdp_info = _cdp_is_alive(cdp_url)
    pw_ok = _playwright_installed()
    ego_ok = _ego_installed()

    tabs: List[dict] = []
    flow_project_tab: Optional[str] = None
    probe_err: Optional[str] = None

    if (cdp_ok and pw_ok) or ego_ok:
        try:
            res = run_hualun_cli(["tabs"], cdp_url=cdp_url, timeout=20)
            if isinstance(res, dict):
                tabs = res.get("tabs", [])
                for t in tabs:
                    if re.match(r"^https://flow\.google\.com/project/[0-9a-f-]+", str(t.get("url") or "")):
                        flow_project_tab = t.get("tab")
                        break
        except Exception as e:
            probe_err = str(e)[:260]

    ready = bool(((cdp_ok and pw_ok) or ego_ok) and not probe_err)
    if ready:
        mode = "chrome_cdp" if (cdp_ok and pw_ok) else "ego_browser"
        msg = (
            f"✅ 浏览器控制已就绪（{cdp_info if mode == 'chrome_cdp' else 'Ego Browser'}）"
            + (f" · 已检测到 Flow 项目页 {flow_project_tab}" if flow_project_tab else " · 将自动新建 Flow 项目页")
        )
    elif cdp_ok and not pw_ok:
        mode = "missing_playwright"
        msg = "⚠️ 已检测到 Chrome/Edge 9222 调试端口，但缺少 Python `playwright` 包，请运行 `pip install playwright`"
    elif not cdp_ok and not ego_ok:
        mode = "browser_not_started"
        msg = "未检测到已开启 9222 调试端口的 Chrome/Edge。Windows 请双击项目目录中的 `launch_chrome_for_flow.bat` 启动并登录 flow.google.com。"
    else:
        mode = "error"
        msg = f"⚠️ 浏览器桥接检查异常：{probe_err}"

    return {
        "ready": ready,
        "mode": mode,
        "cdp_url": cdp_url,
        "cdp_alive": cdp_ok,
        "playwright_installed": pw_ok,
        "ego_installed": ego_ok,
        "flow_project_tab": flow_project_tab,
        "tabs": tabs,
        "message": msg,
    }


def ensure_flow_project_tab(tab_override: Optional[str] = None, cdp_url: str = DEFAULT_CDP_URL) -> str:
    """Reuse an open Flow project tab or open https://flow.google.com/ and click '新建项目'."""
    if tab_override:
        return tab_override

    st = get_hualun_status(cdp_url=cdp_url)
    if not st["ready"]:
        raise RuntimeError(st["message"])
    if st.get("flow_project_tab"):
        return str(st["flow_project_tab"])

    opened = run_hualun_cli(["open", "--url", "https://flow.google.com/", "--new-project"], cdp_url=cdp_url, timeout=90)
    if isinstance(opened, dict) and opened.get("tab"):
        return str(opened["tab"])
    raise RuntimeError(f"打开 Google Flow 新项目失败: {opened}")


def _extract_result_file(work_res: Any) -> Optional[Path]:
    if isinstance(work_res, dict):
        f = work_res.get("file")
        if f and Path(f).exists():
            return Path(f)
        files = work_res.get("files") or []
        for cand in files:
            if cand and Path(cand).exists():
                return Path(cand)
    return None


def _stage_unique_upload(project_dir: Path, fp: Path, tag: str) -> Path:
    """Copy a local asset with a unique run tag so repeated uploads in the same Flow project never collide."""
    stage_dir = project_dir / "_flow_uploads"
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged = stage_dir / f"{tag}_{fp.name}"
    shutil.copy2(fp, staged)
    return staged


def _attach_and_select_ingredients(
    active_tab: str,
    files: List[Path],
    project_dir: Path,
    tag: str,
    own_media: bool = True,
    cdp_url: str = DEFAULT_CDP_URL,
) -> List[Path]:
    """Clear leftover chips, then upload + select each ingredient file into the Flow prompt box."""
    run_hualun_cli(["clear-ingredients", "--tab", active_tab], cdp_url=cdp_url)
    staged_files: List[Path] = []
    for idx, fp in enumerate(files):
        staged = _stage_unique_upload(project_dir, fp, f"{tag}_{idx + 1}")
        args = ["attach-file", "--tab", active_tab, "--slot", "ingredient", "--file", str(staged.resolve())]
        if own_media:
            args.append("--own-media")
        up_res = run_hualun_cli(args, cdp_url=cdp_url)
        res_name = (
            up_res.get("resource_name")
            if isinstance(up_res, dict) and up_res.get("resource_name")
            else (staged.stem if staged.suffix.lower() in (".mp4", ".mov") else staged.name)
        )
        run_hualun_cli(
            ["select-uploaded", "--tab", active_tab, "--slot", "ingredient", "--filename", res_name],
            cdp_url=cdp_url,
        )
        staged_files.append(staged)
    return staged_files


def edit_keyframe_via_hualun(
    project: ProjectData,
    shot: ShotInfo,
    project_dir: Path,
    frame_role: str = "start",
    model: str = "Nano Banana 3",
    max_credits: int = 20,
    own_media: bool = True,
    cross_shot_anchor: bool = True,
    tab: Optional[str] = None,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """
    Drive local logged-in Google Flow via `hualun-flow` to edit `shot_XX_start.png` using Nano Banana,
    verifying credits against `max_credits` before submission and saving the downloaded 2K image.
    Supports cross-shot visual continuity anchor (Shot 2+ inherits Shot 1's edited keyframe lighting & identity)
    and optional garment back/detail references within Flow's 4-ingredient slot cap.
    """
    role = "end" if frame_role == "end" else "start"
    src_rel = shot.end_frame_path if role == "end" else shot.start_frame_path
    if not src_rel or not (project_dir / src_rel).exists():
        raise FileNotFoundError(f"缺少镜头原片{'尾帧' if role == 'end' else '首帧'}图像")

    active_tab = ensure_flow_project_tab(tab_override=tab, cdp_url=cdp_url)
    aspect = project.assets.aspect_ratio if project.assets.aspect_ratio in ("16:9", "9:16", "4:3", "1:1", "3:4") else "9:16"

    # 1. Clear leftover chips BEFORE configure (a leftover video chip hides model dropdown & duration slider)
    run_hualun_cli(["clear-ingredients", "--tab", active_tab], cdp_url=cdp_url)
    run_hualun_cli(
        ["configure", "--tab", active_tab, "--kind", "image", "--model", model, "--aspect", aspect, "--count", "1"],
        cdp_url=cdp_url,
    )

    # 2. Attach reference images (strictly <= 4 slots in Flow):
    #    Image 1: original shot keyframe (pose & framing lock)
    #    Image 2: for Shot 2+, prefer Shot 1's edited anchor (cross-shot identity + lighting lock) if enabled,
    #             otherwise target model headshot
    #    Image 3: target garment front (or garment back when editing an end/turn frame if provided)
    #    Image 1: original shot keyframe (pose & framing template)
    #    Image 2: 3-in-1 identity board OR prev cross-shot anchor OR target model
    #    Image 3: look's verified try-on photo OR garment front/back
    #    Image 4: look's clean background OR global background
    from .identity_and_looks import resolve_shot_look

    resolved = resolve_shot_look(project, shot)
    raw_refs: List[Path] = [project_dir / src_rel]
    prev_anchor = (
        next(
            (
                s.edited_start_frame_path
                for s in project.shots
                if s.index < shot.index and s.edited_start_frame_path and s.look_id == shot.look_id
            ),
            None,
        )
        if cross_shot_anchor
        else None
    )
    if prev_anchor and (project_dir / prev_anchor).exists():
        raw_refs.append(project_dir / prev_anchor)
    elif project.assets.identity_board_path and (project_dir / project.assets.identity_board_path).exists():
        raw_refs.append(project_dir / project.assets.identity_board_path)
    elif project.assets.model_image_path and (project_dir / project.assets.model_image_path).exists():
        raw_refs.append(project_dir / project.assets.model_image_path)

    primary_garment = (
        project.assets.garment_back_path
        if (role == "end" and not resolved["look_id"] and project.assets.garment_back_path and (project_dir / project.assets.garment_back_path).exists())
        else (resolved["tryon_path"] or resolved["garment_path"])
    )
    if primary_garment and (project_dir / primary_garment).exists():
        cand = project_dir / primary_garment
        if cand not in raw_refs:
            raw_refs.append(cand)

    if resolved["bg_path"] and (project_dir / resolved["bg_path"]).exists():
        cand = project_dir / resolved["bg_path"]
        if cand not in raw_refs:
            raw_refs.append(cand)
    elif len(raw_refs) < 4:
        for extra_attr in ("product_detail_path", "garment_back_path", "model_image_path"):
            rel = getattr(project.assets, extra_attr, None)
            if rel and (project_dir / rel).exists():
                cand = project_dir / rel
                if cand not in raw_refs:
                    raw_refs.append(cand)
                    if len(raw_refs) >= 4:
                        break
    raw_refs = raw_refs[:4]

    req_id = f"kf_{project.project_id[-6:]}_{shot.shot_id}_{role}_{uuid.uuid4().hex[:6]}"
    ref_files = _attach_and_select_ingredients(
        active_tab=active_tab,
        files=raw_refs,
        project_dir=project_dir,
        tag=req_id,
        own_media=own_media,
        cdp_url=cdp_url,
    )

    # 3. Quote credits & enforce safety budget
    quote_obj = run_hualun_cli(["quote", "--tab", active_tab], cdp_url=cdp_url)
    credits = int(quote_obj.get("credits", 0)) if isinstance(quote_obj, dict) else 0
    if credits > max_credits:
        raise RuntimeError(f"点数超出安全上限：当前 Flow 报价需消耗 {credits} 点，超过设定上限 {max_credits} 点，已拦截未提交！")

    prompt_text = shot.keyframe_prompt_en
    if prev_anchor and (project_dir / prev_anchor).exists():
        prompt_text += " Match the exact lighting temperature, skin tone, outfit shade, and camera look of Image 2 for seamless cross-shot continuity."

    with tempfile.TemporaryDirectory() as tmp:
        q_file = Path(tmp) / "quote.json"
        p_file = Path(tmp) / "prompt.txt"
        q_file.write_text(json.dumps(quote_obj, ensure_ascii=False), encoding="utf-8")
        p_file.write_text(prompt_text, encoding="utf-8")

        enq_args = [
            "enqueue",
            "--tab", active_tab,
            "--prompt-file", str(p_file),
            "--quote-file", str(q_file),
            "--approve-credits", str(credits),
            "--request-id", req_id,
        ]
        for fp in ref_files:
            enq_args += ["--ingredient-file", str(fp.resolve())]
        run_hualun_cli(enq_args, cdp_url=cdp_url)

    # 4. Execute serial queue & retrieve verified downloaded 2K image
    work_res = run_hualun_cli(["work", "--timeout", "240", "--request-id", req_id], cdp_url=cdp_url, timeout=320)
    downloaded = _extract_result_file(work_res)
    if not downloaded:
        raise RuntimeError(f"hualun-flow 未返回已下载图片文件，状态: {work_res}")

    out_rel = f"edited_frames/{shot.shot_id}_edited_{role}{downloaded.suffix or '.png'}"
    out_abs = project_dir / out_rel
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(downloaded, out_abs)
    return {
        "rel_path": out_rel,
        "credits": credits,
        "tab": active_tab,
        "request_id": req_id,
        "asset_id": work_res.get("asset") if isinstance(work_res, dict) else None,
    }


def _run_image_gen_via_hualun(
    *,
    active_tab: str,
    project_dir: Path,
    raw_refs: List[Path],
    prompt_text: str,
    aspect: str,
    req_id: str,
    model: str,
    max_credits: int,
    own_media: bool,
    cdp_url: str,
) -> dict[str, Any]:
    """Shared credit-guarded Nano Banana image generation helper for identity sheets & multi-look try-on."""
    run_hualun_cli(["clear-ingredients", "--tab", active_tab], cdp_url=cdp_url)
    run_hualun_cli(
        ["configure", "--tab", active_tab, "--kind", "image", "--model", model, "--aspect", aspect, "--count", "1"],
        cdp_url=cdp_url,
    )
    ref_files = _attach_and_select_ingredients(
        active_tab=active_tab,
        files=raw_refs[:4],
        project_dir=project_dir,
        tag=req_id,
        own_media=own_media,
        cdp_url=cdp_url,
    )
    quote_obj = run_hualun_cli(["quote", "--tab", active_tab], cdp_url=cdp_url)
    credits = int(quote_obj.get("credits", 0)) if isinstance(quote_obj, dict) else 0
    if credits > max_credits:
        raise RuntimeError(f"点数超出安全上限：当前 Flow 报价需消耗 {credits} 点，超过设定上限 {max_credits} 点，已拦截未提交！")

    with tempfile.TemporaryDirectory() as tmp:
        q_file = Path(tmp) / "quote.json"
        p_file = Path(tmp) / "prompt.txt"
        q_file.write_text(json.dumps(quote_obj, ensure_ascii=False), encoding="utf-8")
        p_file.write_text(prompt_text, encoding="utf-8")
        enq_args = [
            "enqueue",
            "--tab", active_tab,
            "--prompt-file", str(p_file),
            "--quote-file", str(q_file),
            "--approve-credits", str(credits),
            "--request-id", req_id,
        ]
        for fp in ref_files:
            enq_args += ["--ingredient-file", str(fp.resolve())]
        run_hualun_cli(enq_args, cdp_url=cdp_url)

    work_res = run_hualun_cli(["work", "--timeout", "240", "--request-id", req_id], cdp_url=cdp_url, timeout=320)
    downloaded = _extract_result_file(work_res)
    if not downloaded:
        raise RuntimeError(f"hualun-flow 未返回已下载图片文件，状态: {work_res}")
    return {
        "downloaded": downloaded,
        "credits": credits,
        "request_id": req_id,
        "asset_id": work_res.get("asset") if isinstance(work_res, dict) else None,
    }


def generate_identity_sheet_via_hualun(
    project: ProjectData,
    project_dir: Path,
    sheet_type: str = "three_view",
    model: str = "Nano Banana 3",
    max_credits: int = 20,
    own_media: bool = True,
    tab: Optional[str] = None,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """
    Stage 1 (`定人物底`): Generate 3:4 White-BG 3-View Turnaround (`three_view`) or 4:3 6-Angle Identity Sheet
    (`six_angle`) from the single uploaded model portrait, then auto-composite `assets/identity_board.png`.
    """
    from .identity_and_looks import build_identity_board, build_identity_foundation_prompts

    if not project.assets.model_image_path or not (project_dir / project.assets.model_image_path).exists():
        raise FileNotFoundError("请先上传「新模特参考图」再生成三视图或六角度身份板")

    is_six = sheet_type == "six_angle"
    prompts = build_identity_foundation_prompts(project.assets.model_desc)
    prompt_text = (
        (project.identity_six_angle_prompt_en or prompts["six_angle_en"])
        if is_six
        else (project.identity_three_view_prompt_en or prompts["three_view_en"])
    )
    aspect = "4:3" if is_six else "3:4"
    active_tab = ensure_flow_project_tab(tab_override=tab, cdp_url=cdp_url)
    req_id = f"id_{'6a' if is_six else '3v'}_{project.project_id[-6:]}_{uuid.uuid4().hex[:6]}"

    res = _run_image_gen_via_hualun(
        active_tab=active_tab,
        project_dir=project_dir,
        raw_refs=[project_dir / project.assets.model_image_path],
        prompt_text=prompt_text,
        aspect=aspect,
        req_id=req_id,
        model=model,
        max_credits=max_credits,
        own_media=own_media,
        cdp_url=cdp_url,
    )
    out_rel = f"assets/identity_{'six_angle' if is_six else 'three_view'}{res['downloaded'].suffix or '.png'}"
    out_abs = project_dir / out_rel
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(res["downloaded"], out_abs)

    if is_six:
        project.assets.six_angle_sheet_path = out_rel
    else:
        project.assets.three_view_sheet_path = out_rel
    board_rel = build_identity_board(project, project_dir)
    return {
        "rel_path": out_rel,
        "identity_board_path": board_rel,
        "credits": res["credits"],
        "tab": active_tab,
        "request_id": req_id,
    }


def generate_look_tryon_via_hualun(
    project: ProjectData,
    look: OutfitLook,
    project_dir: Path,
    model: str = "Nano Banana 3",
    max_credits: int = 20,
    own_media: bool = True,
    tab: Optional[str] = None,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """
    Stage 2 (`白底全身试穿上身效果图`): Wire `[model + 3-view + 6-angle + look.garment_image]` (max 4 ingredients)
    into Google Flow Nano Banana 3 (3:4) to generate a studio white-BG full-body try-on photo for pre-video QA.
    """
    from .identity_and_looks import build_look_tryon_prompts

    if not look.garment_image_path or not (project_dir / look.garment_image_path).exists():
        raise FileNotFoundError(f"请先为「{look.name}」上传服装白底平铺套图")

    raw_refs: List[Path] = []
    for rel in (
        project.assets.model_image_path,
        project.assets.three_view_sheet_path,
        project.assets.six_angle_sheet_path,
        look.garment_image_path,
    ):
        if rel and (project_dir / rel).exists():
            cand = project_dir / rel
            if cand not in raw_refs:
                raw_refs.append(cand)

    t_en, t_zh = build_look_tryon_prompts(look, project.assets.model_desc)
    prompt_text = look.tryon_prompt_en or t_en
    look.tryon_prompt_en = prompt_text
    look.tryon_prompt_zh = look.tryon_prompt_zh or t_zh

    active_tab = ensure_flow_project_tab(tab_override=tab, cdp_url=cdp_url)
    req_id = f"tryon_{project.project_id[-6:]}_{look.look_id}_{uuid.uuid4().hex[:6]}"
    res = _run_image_gen_via_hualun(
        active_tab=active_tab,
        project_dir=project_dir,
        raw_refs=raw_refs[:4],
        prompt_text=prompt_text,
        aspect="3:4",
        req_id=req_id,
        model=model,
        max_credits=max_credits,
        own_media=own_media,
        cdp_url=cdp_url,
    )
    out_rel = f"looks/{look.look_id}_tryon{res['downloaded'].suffix or '.png'}"
    out_abs = project_dir / out_rel
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(res["downloaded"], out_abs)
    look.tryon_image_path = out_rel
    return {
        "rel_path": out_rel,
        "credits": res["credits"],
        "tab": active_tab,
        "request_id": req_id,
    }


def _submit_single_video_edit_pass(
    *,
    active_tab: str,
    project_dir: Path,
    raw_refs: List[Path],
    prompt_text: str,
    req_id: str,
    model: str,
    aspect: str,
    resolution: str,
    output_resolution: str,
    dur_int: int,
    max_credits: int,
    own_media: bool,
    cdp_url: str,
) -> dict[str, Any]:
    """Execute one credit-guarded Omni 1.2 Flash in-place video-edit pass and return downloaded path + credits."""
    run_hualun_cli(["clear-ingredients", "--tab", active_tab], cdp_url=cdp_url)
    run_hualun_cli(
        [
            "configure",
            "--tab", active_tab,
            "--kind", "video",
            "--mode", "ingredients",
            "--model", model,
            "--aspect", aspect,
            "--resolution", resolution,
            "--duration", str(dur_int),
            "--count", "1",
        ],
        cdp_url=cdp_url,
    )
    ref_files = _attach_and_select_ingredients(
        active_tab=active_tab,
        files=raw_refs[:4],
        project_dir=project_dir,
        tag=req_id,
        own_media=own_media,
        cdp_url=cdp_url,
    )
    quote_obj = run_hualun_cli(["quote", "--tab", active_tab], cdp_url=cdp_url)
    credits = int(quote_obj.get("credits", 0)) if isinstance(quote_obj, dict) else 0
    if credits > max_credits:
        raise RuntimeError(f"点数超出安全上限：当前 Flow 报价需消耗 {credits} 点，超过设定上限 {max_credits} 点，已拦截未提交！")

    with tempfile.TemporaryDirectory() as tmp:
        q_file = Path(tmp) / "quote.json"
        p_file = Path(tmp) / "prompt.txt"
        q_file.write_text(json.dumps(quote_obj, ensure_ascii=False), encoding="utf-8")
        p_file.write_text(prompt_text, encoding="utf-8")

        enq_args = [
            "enqueue",
            "--tab", active_tab,
            "--prompt-file", str(p_file),
            "--quote-file", str(q_file),
            "--approve-credits", str(credits),
            "--request-id", req_id,
            "--output-resolution", output_resolution,
        ]
        for fp in ref_files:
            enq_args += ["--ingredient-file", str(fp)]
        run_hualun_cli(enq_args, cdp_url=cdp_url)

    work_res = run_hualun_cli(["work", "--timeout", "360", "--request-id", req_id], cdp_url=cdp_url, timeout=450)
    downloaded = _extract_result_file(work_res)
    if not downloaded:
        raise RuntimeError(f"hualun-flow 未返回已下载视频文件，状态: {work_res}")
    return {
        "downloaded": downloaded,
        "credits": credits,
        "request_id": req_id,
        "asset_id": work_res.get("asset") if isinstance(work_res, dict) else None,
    }


def _submit_frames_video_pass(
    *,
    active_tab: str,
    start_file: Path,
    end_file: Optional[Path],
    prompt_text: str,
    req_id: str,
    model: str,
    aspect: str,
    resolution: str,
    output_resolution: str,
    dur_int: int,
    max_credits: int,
    own_media: bool,
    cdp_url: str,
) -> dict[str, Any]:
    """Execute one credit-guarded Frames-mode pass uploading ONLY edited start/end keyframes (zero source video)."""
    run_hualun_cli(
        [
            "configure",
            "--tab", active_tab,
            "--kind", "video",
            "--mode", "frames",
            "--model", model,
            "--aspect", aspect,
            "--resolution", resolution,
            "--duration", str(dur_int),
            "--count", "1",
        ],
        cdp_url=cdp_url,
    )
    s_args = ["attach-file", "--tab", active_tab, "--slot", "start", "--file", str(start_file.resolve())]
    if own_media:
        s_args.append("--own-media")
    run_hualun_cli(s_args, cdp_url=cdp_url)

    if end_file is not None:
        e_args = ["attach-file", "--tab", active_tab, "--slot", "end", "--file", str(end_file.resolve())]
        if own_media:
            e_args.append("--own-media")
        run_hualun_cli(e_args, cdp_url=cdp_url)

    quote_obj = run_hualun_cli(["quote", "--tab", active_tab], cdp_url=cdp_url)
    credits = int(quote_obj.get("credits", 0)) if isinstance(quote_obj, dict) else 0
    if credits > max_credits:
        raise RuntimeError(f"点数超出安全上限：当前 Flow 报价需消耗 {credits} 点，超过设定上限 {max_credits} 点，已拦截未提交！")

    with tempfile.TemporaryDirectory() as tmp:
        q_file = Path(tmp) / "quote.json"
        p_file = Path(tmp) / "prompt.txt"
        q_file.write_text(json.dumps(quote_obj, ensure_ascii=False), encoding="utf-8")
        p_file.write_text(prompt_text, encoding="utf-8")

        enq_args = [
            "enqueue",
            "--tab", active_tab,
            "--prompt-file", str(p_file),
            "--quote-file", str(q_file),
            "--approve-credits", str(credits),
            "--request-id", req_id,
            "--output-resolution", output_resolution,
            "--start-image-file", str(start_file.resolve()),
        ]
        if end_file is not None:
            enq_args += ["--end-image-file", str(end_file.resolve())]
        run_hualun_cli(enq_args, cdp_url=cdp_url)

    work_res = run_hualun_cli(["work", "--timeout", "360", "--request-id", req_id], cdp_url=cdp_url, timeout=450)
    downloaded = _extract_result_file(work_res)
    if not downloaded:
        raise RuntimeError(f"hualun-flow 未返回已下载视频文件，状态: {work_res}")
    return {
        "downloaded": downloaded,
        "credits": credits,
        "request_id": req_id,
        "asset_id": work_res.get("asset") if isinstance(work_res, dict) else None,
    }


def generate_shot_video_via_hualun(
    project: ProjectData,
    shot: ShotInfo,
    project_dir: Path,
    model: str = "Omni 1.2 Flash",
    mode: str = "ingredients",
    resolution: str = "360",
    output_resolution: str = "720",
    max_credits: int = 60,
    own_media: bool = True,
    use_pass1_only: bool = False,
    two_pass: bool = False,
    tab: Optional[str] = None,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """
    Drive local logged-in Google Flow via `hualun-flow`:
      - `mode="depth"` (Infinite-Canvas Depth-Lock): Uploads `shot_XX_depth_flow_input.mp4` (grayscale 3D depth map,
        ZERO original blogger face!) + `edited_start` or `look_tryon` + clean background + `identity_board.png`.
        Eliminates source-video prominent-person blocks while locking 100% body choreography & hand gestures!
      - `mode="frames"`: Uploads ONLY `shot_XX_edited_start.png` (+ optional `shot_XX_edited_end.png`) with ZERO
        third-party source video uploaded.
      - `mode="ingredients"` (default): Strict 1:1 In-Place Video Editing using original `shot_XX_flow_input.mp4`
        (single-pass or `two_pass=True`).
      - Strictly enforces total `credits <= max_credits` across all passes before submitting!
    """
    if resolution not in ("360", "720"):
        resolution = "360"
    if output_resolution not in ("360", "720", "1080"):
        output_resolution = resolution
    active_mode = mode if mode in ("ingredients", "frames", "depth") else "ingredients"

    active_tab = ensure_flow_project_tab(tab_override=tab, cdp_url=cdp_url)
    aspect = project.assets.aspect_ratio if project.assets.aspect_ratio in ("16:9", "9:16") else "9:16"
    dur_int = int(max(3, min(15, shot.flow_input_duration_sec or shot.recommended_flow_duration or round(shot.duration_sec))))

    if active_mode == "depth":
        from .depth_extractor import extract_depth_video
        from .identity_and_looks import build_shot_depth_prompts, resolve_shot_look

        depth_rel = shot.depth_clip_path
        if not depth_rel or not (project_dir / depth_rel).exists():
            src_clip_rel = shot.flow_input_clip_path or shot.clip_path
            if not src_clip_rel or not (project_dir / src_clip_rel).exists():
                raise FileNotFoundError(f"缺少镜头 {shot.shot_id} 的原视频片段，无法提取深度黑白视频")
            depth_rel = f"shots/{shot.shot_id}_depth_flow_input.mp4"
            _, engine_used = extract_depth_video(
                src_video=project_dir / src_clip_rel,
                out_mp4=project_dir / depth_rel,
                target_fps=24.0,
                max_width=540,
                pad_to_exact_sec=dur_int,
            )
            shot.depth_clip_path = depth_rel
            project.depth_engine_used = engine_used

        resolved = resolve_shot_look(project, shot)
        depth_refs: List[Path] = [project_dir / depth_rel]
        # Slot 2: real-scene edited start OR white-BG try-on photo OR garment flat-lay
        visual_anchor_rel = (
            shot.edited_start_frame_path
            if (shot.edited_start_frame_path and (project_dir / shot.edited_start_frame_path).exists())
            else (resolved["tryon_path"] or resolved["garment_path"])
        )
        if visual_anchor_rel and (project_dir / visual_anchor_rel).exists():
            depth_refs.append(project_dir / visual_anchor_rel)
        # Slot 3: clean background image (for look or global)
        if resolved["bg_path"] and (project_dir / resolved["bg_path"]).exists():
            cand = project_dir / resolved["bg_path"]
            if cand not in depth_refs:
                depth_refs.append(cand)
        # Slot 4: 3-in-1 identity board (or model portrait) for rock-solid face & head-to-body ratio
        id_rel = (
            project.assets.identity_board_path
            if (project.assets.identity_board_path and (project_dir / project.assets.identity_board_path).exists())
            else project.assets.model_image_path
        )
        if id_rel and (project_dir / id_rel).exists() and len(depth_refs) < 4:
            cand = project_dir / id_rel
            if cand not in depth_refs:
                depth_refs.append(cand)

        d_en, d_zh = build_shot_depth_prompts(project, shot, project_dir)
        depth_prompt = shot.flow_depth_prompt_en or d_en
        shot.flow_depth_prompt_en = depth_prompt
        shot.flow_depth_prompt_zh = shot.flow_depth_prompt_zh or d_zh

        req_id = f"vid_{project.project_id[-6:]}_{shot.shot_id}_dp_{uuid.uuid4().hex[:6]}"
        res = _submit_single_video_edit_pass(
            active_tab=active_tab,
            project_dir=project_dir,
            raw_refs=depth_refs[:4],
            prompt_text=depth_prompt,
            req_id=req_id,
            model=model,
            aspect=aspect,
            resolution=resolution,
            output_resolution=output_resolution,
            dur_int=dur_int,
            max_credits=max_credits,
            own_media=own_media,
            cdp_url=cdp_url,
        )
        out_rel = f"flow_outputs/{shot.shot_id}_flow.mp4"
        out_abs = project_dir / out_rel
        out_abs.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(res["downloaded"], out_abs)
        return {
            "rel_path": out_rel,
            "credits": int(res["credits"]),
            "two_pass": False,
            "mode": "depth",
            "depth_clip_path": depth_rel,
            "tab": active_tab,
            "request_id": req_id,
            "asset_id": res.get("asset_id"),
        }

    if active_mode == "frames":
        if not shot.edited_start_frame_path or not (project_dir / shot.edited_start_frame_path).exists():
            raise FileNotFoundError(f"首尾帧安全模式需要先完成第 2 步并拥有改后首帧 ({shot.shot_id}_edited_start.png)")
        start_file = (project_dir / shot.edited_start_frame_path).resolve()
        end_file: Optional[Path] = (
            (project_dir / shot.edited_end_frame_path).resolve()
            if (shot.edited_end_frame_path and (project_dir / shot.edited_end_frame_path).exists())
            else None
        )
        if end_file is not None:
            dur_int = min(10, dur_int)  # Two-frame interpolation cap = 10s
        frames_prompt = (
            f"Single continuous unbroken commercial fashion lookbook shot with no scene cuts. "
            f"Camera movement: {shot.camera.motion_prompt_en}. "
            f"Smooth natural motion matching the outfit ({project.assets.garment_desc}) and environment "
            f"({project.assets.background_desc}) with realistic cloth physics. "
            f"{f'Action choreography: {shot.shot_note_zh}. ' if shot.shot_note_zh.strip() else ''}"
            f"No dialogue, no background music."
        )
        req_id = f"vid_{project.project_id[-6:]}_{shot.shot_id}_fr_{uuid.uuid4().hex[:6]}"
        res = _submit_frames_video_pass(
            active_tab=active_tab,
            start_file=start_file,
            end_file=end_file,
            prompt_text=frames_prompt,
            req_id=req_id,
            model=model,
            aspect=aspect,
            resolution=resolution,
            output_resolution=output_resolution,
            dur_int=dur_int,
            max_credits=max_credits,
            own_media=own_media,
            cdp_url=cdp_url,
        )
        out_rel = f"flow_outputs/{shot.shot_id}_flow.mp4"
        out_abs = project_dir / out_rel
        out_abs.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(res["downloaded"], out_abs)
        return {
            "rel_path": out_rel,
            "credits": int(res["credits"]),
            "two_pass": False,
            "mode": "frames",
            "tab": active_tab,
            "request_id": req_id,
            "asset_id": res.get("asset_id"),
        }

    src_vid_rel = shot.flow_input_clip_path if (shot.flow_input_clip_path and (project_dir / shot.flow_input_clip_path).exists()) else shot.clip_path
    if not src_vid_rel or not (project_dir / src_vid_rel).exists():
        raise FileNotFoundError(f"缺少镜头 {shot.shot_id} 的 Flow 输入视频片段")

    anchor_path: Optional[Path] = None
    if shot.edited_start_frame_path and (project_dir / shot.edited_start_frame_path).exists():
        anchor_path = project_dir / shot.edited_start_frame_path
    elif project.assets.garment_front_path and (project_dir / project.assets.garment_front_path).exists():
        anchor_path = project_dir / project.assets.garment_front_path

    garment_back_path: Optional[Path] = (
        project_dir / project.assets.garment_back_path
        if (project.assets.garment_back_path and (project_dir / project.assets.garment_back_path).exists())
        else None
    )
    bg_path: Optional[Path] = (
        project_dir / project.assets.background_image_path
        if (project.assets.background_image_path and (project_dir / project.assets.background_image_path).exists())
        else None
    )

    # Full Two-Pass 1:1 Ultra-Lock (only needed when replacing background!)
    if two_pass and bg_path is not None:
        pass1_refs: List[Path] = [project_dir / src_vid_rel]
        if anchor_path:
            pass1_refs.append(anchor_path)
        if garment_back_path:
            pass1_refs.append(garment_back_path)

        p1_prompt = shot.flow_pass1_prompt_en or shot.flow_prompt_en
        p1_req_id = f"vid_{project.project_id[-6:]}_{shot.shot_id}_p1_{uuid.uuid4().hex[:6]}"
        p1_res = _submit_single_video_edit_pass(
            active_tab=active_tab,
            project_dir=project_dir,
            raw_refs=pass1_refs,
            prompt_text=p1_prompt,
            req_id=p1_req_id,
            model=model,
            aspect=aspect,
            resolution=resolution,
            output_resolution=resolution,  # Pass 1 intermediate matches draft res to feed Pass 2 fast
            dur_int=dur_int,
            max_credits=max_credits,
            own_media=own_media,
            cdp_url=cdp_url,
        )
        p1_rel = f"flow_outputs/{shot.shot_id}_pass1.mp4"
        p1_abs = project_dir / p1_rel
        p1_abs.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p1_res["downloaded"], p1_abs)

        remaining_credits = max(0, max_credits - int(p1_res["credits"]))
        pass2_refs: List[Path] = [p1_abs, bg_path]
        if anchor_path:
            pass2_refs.append(anchor_path)
        p2_prompt = shot.flow_pass2_prompt_en or shot.flow_prompt_en
        p2_req_id = f"vid_{project.project_id[-6:]}_{shot.shot_id}_p2_{uuid.uuid4().hex[:6]}"
        p2_res = _submit_single_video_edit_pass(
            active_tab=active_tab,
            project_dir=project_dir,
            raw_refs=pass2_refs,
            prompt_text=p2_prompt,
            req_id=p2_req_id,
            model=model,
            aspect=aspect,
            resolution=resolution,
            output_resolution=output_resolution,
            dur_int=dur_int,
            max_credits=remaining_credits,
            own_media=own_media,
            cdp_url=cdp_url,
        )
        out_rel = f"flow_outputs/{shot.shot_id}_flow.mp4"
        out_abs = project_dir / out_rel
        shutil.copy2(p2_res["downloaded"], out_abs)
        return {
            "rel_path": out_rel,
            "pass1_rel_path": p1_rel,
            "credits": int(p1_res["credits"]) + int(p2_res["credits"]),
            "two_pass": True,
            "tab": active_tab,
            "request_id": p2_req_id,
            "asset_id": p2_res.get("asset_id"),
        }

    # Single-Pass In-Place Video Edit (automatically uses Pass 1 BG-preserving prompt when no custom background!)
    raw_refs: List[Path] = [project_dir / src_vid_rel]
    if anchor_path:
        raw_refs.append(anchor_path)
    if garment_back_path:
        raw_refs.append(garment_back_path)

    keep_orig_bg = use_pass1_only or (bg_path is None)
    prompt_to_use = (
        shot.flow_pass1_prompt_en
        if (keep_orig_bg and shot.flow_pass1_prompt_en)
        else shot.flow_prompt_en
    )
    req_id = f"vid_{project.project_id[-6:]}_{shot.shot_id}_{uuid.uuid4().hex[:6]}"
    res = _submit_single_video_edit_pass(
        active_tab=active_tab,
        project_dir=project_dir,
        raw_refs=raw_refs,
        prompt_text=prompt_to_use,
        req_id=req_id,
        model=model,
        aspect=aspect,
        resolution=resolution,
        output_resolution=output_resolution,
        dur_int=dur_int,
        max_credits=max_credits,
        own_media=own_media,
        cdp_url=cdp_url,
    )
    out_rel = f"flow_outputs/{shot.shot_id}_flow.mp4"
    out_abs = project_dir / out_rel
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(res["downloaded"], out_abs)
    return {
        "rel_path": out_rel,
        "credits": int(res["credits"]),
        "two_pass": False,
        "tab": active_tab,
        "request_id": req_id,
        "asset_id": res.get("asset_id"),
    }

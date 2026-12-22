from __future__ import annotations

"""
Pluggable Step 3 Video Generation Adapter Architecture.

Default workflow uses Google Flow (https://flow.google.com) via Task Pack export + drag-and-drop import,
because Google Flow's web studio (Omni Flash 1.2 / Veo 3.1 Lite / Nano Banana 3) has no public API.

Developers optimizing on top of this open-source project can implement `VideoGeneratorAdapter`
to plug in:
  1. Official Gemini API (`google-genai` SDK: gemini-omni-1.2-flash / Veo / Nano Banana)
  2. Local ComfyUI API (Wan-Animate-2 / VACE / Go-with-the-Flow / SCAIL-2)
  3. Local WanGP / MiniMax-H3 (Ref2VA) inference server
"""

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, Optional

from ..models import ProjectData, ShotInfo


class VideoGeneratorAdapter(ABC):
    name: str = "base"

    @abstractmethod
    def generate_shot(
        self,
        project: ProjectData,
        shot: ShotInfo,
        project_dir: Path,
        output_path: Path,
    ) -> Path:
        """Generate or acquire a replicated video clip for `shot` and save it to `output_path`."""


class GoogleFlowManualAdapter(VideoGeneratorAdapter):
    """Default adapter: user generates clips in flow.google.com and uploads them back to the studio."""

    name = "google_flow_manual"

    def generate_shot(
        self,
        project: ProjectData,
        shot: ShotInfo,
        project_dir: Path,
        output_path: Path,
    ) -> Path:
        if shot.generated_clip_path and (project_dir / shot.generated_clip_path).exists():
            return project_dir / shot.generated_clip_path
        raise RuntimeError(
            f"镜头 {shot.shot_id} 尚未上传 Google Flow 生成结果。请先导出任务包并在 flow.google.com 生成后上传。"
        )


class ComfyUILocalAdapterStub(VideoGeneratorAdapter):
    """
    Extension stub for developers who want to automate Step 3 locally with
    ComfyUI + Wan-Animate-2 / SCAIL-2 / VACE / Go-with-the-Flow / MiniMax-H3.
    """

    name = "comfyui_local"

    def __init__(self, server_url: str = "http://127.0.0.1:8188", workflow_template: Optional[Path] = None):
        self.server_url = server_url.rstrip("/")
        self.workflow_template = workflow_template

    def generate_shot(
        self,
        project: ProjectData,
        shot: ShotInfo,
        project_dir: Path,
        output_path: Path,
    ) -> Path:
        raise NotImplementedError(
            "ComfyUI 本地自动化适配器预留接口：请在此处对接 ComfyUI `/prompt` API，"
            "注入 shot.clip_path、shot.edited_start_frame_path 与 shot.flow_prompt_en。"
        )


ADAPTER_REGISTRY: Dict[str, VideoGeneratorAdapter] = {
    GoogleFlowManualAdapter.name: GoogleFlowManualAdapter(),
    ComfyUILocalAdapterStub.name: ComfyUILocalAdapterStub(),
}

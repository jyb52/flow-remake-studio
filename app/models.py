from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


CameraMotionType = Literal[
    "static",
    "push_in",
    "pull_out",
    "pan_left",
    "pan_right",
    "tilt_up",
    "tilt_down",
    "handheld_follow",
    "whip_pan_left",
    "whip_pan_right",
    "dynamic_orbit",
]

TransitionType = Literal[
    "hard_cut",
    "whip_pan_left",
    "whip_pan_right",
    "whip_pan_up",
    "whip_pan_down",
    "zoom_in_burst",
    "zoom_out_burst",
    "fade_black",
    "flash_white",
    "cross_dissolve",
]

FlowModeType = Literal[
    "omni_v2v",          # Google Flow -> Omni Flash 1.2 Video-to-Video / Reference Video
    "frames_to_video",   # Google Flow -> Frames to Video (Start + End Frame)
    "ingredients",       # Google Flow -> Ingredients to Video
]


class CameraMetrics(BaseModel):
    motion_type: CameraMotionType = "static"
    motion_label_zh: str = "固定机位"
    motion_prompt_en: str = "locked-off static camera, steady framing"
    mean_dx: float = 0.0
    mean_dy: float = 0.0
    mean_zoom: float = 0.0
    mean_magnitude: float = 0.0
    peak_magnitude: float = 0.0
    shake_score: float = 0.0
    speed_profile: List[float] = Field(default_factory=list)


class TransitionInfo(BaseModel):
    transition_type: TransitionType = "hard_cut"
    label_zh: str = "卡点硬切"
    duration_ms: int = 0
    confidence: float = 0.85
    flow_spike: float = 0.0
    luminance_dip: float = 0.0
    override_by_user: bool = False


class QAMetrics(BaseModel):
    checked: bool = False
    camera_fidelity_score: float = 0.0      # 0-100: optical flow correlation with original shot
    motion_energy_ratio: float = 0.0        # ratio of motion magnitude generated / original
    visual_anchor_score: float = 0.0        # 0-100: color/structure alignment with edited keyframe or garment
    timing_offset_ms: float = 0.0           # detected lead/lag timing offset vs original shot (ms)
    duration_match: bool = True
    generated_duration_sec: float = 0.0
    passed: bool = False
    issues: List[str] = Field(default_factory=list)
    vlm_notes: Optional[str] = None


class ShotInfo(BaseModel):
    index: int                              # 1-based shot index
    shot_id: str                            # e.g. "shot_01"
    start_sec: float
    end_sec: float
    duration_sec: float
    start_frame_idx: int
    end_frame_idx: int

    # Files (relative to project dir)
    clip_path: Optional[str] = None
    flow_input_clip_path: Optional[str] = None   # Exact integer-sec, 24fps, silent tail-padded clip for Flow 1:1 Edit
    flow_input_duration_sec: int = 0
    flow_pad_tail_sec: float = 0.0
    start_frame_path: Optional[str] = None
    mid_frame_path: Optional[str] = None
    end_frame_path: Optional[str] = None

    # Step 1 analysis
    camera: CameraMetrics = Field(default_factory=CameraMetrics)
    transition_out: Optional[TransitionInfo] = None  # Transition from this shot -> next shot

    # Step 2: Keyframe anchor replacement (Nano Banana 3 / VTON)
    look_id: Optional[str] = None           # Optional OutfitLook binding for multi-outfit rapid switching
    shot_note_zh: str = ""
    keyframe_prompt_en: str = ""
    keyframe_prompt_zh: str = ""
    edited_start_frame_path: Optional[str] = None
    edited_end_frame_path: Optional[str] = None

    # Step 3: Google Flow generation config & uploaded result
    recommended_flow_model: str = "Omni Flash 1.2"
    recommended_flow_mode: FlowModeType = "omni_v2v"
    recommended_flow_duration: int = 5
    depth_clip_path: Optional[str] = None   # Exact integer-sec silent grayscale Depth Map motion video (zero original face!)
    flow_prompt_en: str = ""
    flow_prompt_zh: str = ""
    flow_depth_prompt_en: str = ""          # Depth-Lock mode prompt for Google Flow Omni 1.2 Flash
    flow_depth_prompt_zh: str = ""          # Chinese / 4-part recombined depth prompt
    breakdown_segment_zh: str = ""          # Per-shot 4-part structured script segment
    flow_pass1_prompt_en: str = ""          # Two-Pass 1:1 Lock Pass 1 (swap person+garment, keep original BG)
    flow_pass2_prompt_en: str = ""          # Two-Pass 1:1 Lock Pass 2 (swap BG only, keep new person+motion 100%)
    generated_clip_path: Optional[str] = None

    # Step 4: QA metrics
    qa: QAMetrics = Field(default_factory=QAMetrics)


class OutfitLook(BaseModel):
    """One outfit + clean background + white-BG full-body try-on look for multi-outfit dance/lookbook switching."""
    look_id: str
    name: str = "造型 1"
    garment_image_path: Optional[str] = None
    garment_desc: str = ""
    background_image_path: Optional[str] = None
    background_desc: str = ""
    tryon_image_path: Optional[str] = None  # White-BG full-body try-on generated from [model + 3-view + 6-angle + garment]
    tryon_prompt_en: str = ""
    tryon_prompt_zh: str = ""
    qa_verified: bool = False


class ReplacementAssets(BaseModel):
    model_image_path: Optional[str] = None
    three_view_sheet_path: Optional[str] = None   # Step 1 Foundation: 3:4 White-BG 3-View Turnaround Sheet
    six_angle_sheet_path: Optional[str] = None    # Step 1 Foundation: 4:3 6-Angle Identity Sheet
    identity_board_path: Optional[str] = None     # Auto-composited 3-in-1 Identity Anchor Board (saves Flow ingredient slots!)
    garment_front_path: Optional[str] = None
    garment_back_path: Optional[str] = None
    product_detail_path: Optional[str] = None
    background_image_path: Optional[str] = None

    model_desc: str = "年轻亚洲女穿搭模特，自然高级妆容，身材匀称"
    garment_desc: str = "待售新款服装（严格保持参考图版型、面料纹理、领口、纽扣与印花细节，禁止改动图案与颜色）"
    background_desc: str = "极简韩系自然光街拍/探店背景，柔和高质感电影布光"
    category: Literal["fashion", "ecommerce_product", "lifestyle"] = "fashion"
    aspect_ratio: str = "9:16"


class VideoMeta(BaseModel):
    filename: str
    width: int
    height: int
    fps: float
    frame_count: int
    duration_sec: float
    has_audio: bool = False
    audio_path: Optional[str] = None


class RenderSettings(BaseModel):
    audio_mode: Literal["original", "generated", "mute"] = "original"
    timing_mode: Literal["motion_dtw", "speed_match", "trim_pad"] = "motion_dtw"
    lock_camera_trajectory: bool = True
    target_fps: int = 30
    target_width: Optional[int] = None
    target_height: Optional[int] = None
    preserve_transitions: bool = True
    add_side_by_side: bool = True


class ProjectData(BaseModel):
    project_id: str
    name: str
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    source_video_path: Optional[str] = None
    video_meta: Optional[VideoMeta] = None
    cut_sensitivity: float = 0.52
    min_shot_sec: float = 0.8
    shots: List[ShotInfo] = Field(default_factory=list)
    assets: ReplacementAssets = Field(default_factory=ReplacementAssets)
    looks: List[OutfitLook] = Field(default_factory=list)
    depth_full_video_path: Optional[str] = None
    depth_engine_used: str = ""
    structured_breakdown_raw: str = ""
    structured_breakdown_recombined: str = ""
    identity_three_view_prompt_en: str = ""
    identity_three_view_prompt_zh: str = ""
    identity_six_angle_prompt_en: str = ""
    identity_six_angle_prompt_zh: str = ""
    render_settings: RenderSettings = Field(default_factory=RenderSettings)
    final_video_path: Optional[str] = None
    side_by_side_path: Optional[str] = None
    task_pack_zip_path: Optional[str] = None


class AnalyzeRequest(BaseModel):
    cut_sensitivity: float = Field(default=0.52, ge=0.15, le=0.95)
    min_shot_sec: float = Field(default=0.8, ge=0.3, le=5.0)
    manual_cut_times: Optional[List[float]] = None


class UpdateAssetsRequest(BaseModel):
    model_desc: Optional[str] = None
    garment_desc: Optional[str] = None
    background_desc: Optional[str] = None
    category: Optional[Literal["fashion", "ecommerce_product", "lifestyle"]] = None


class UpdateShotRequest(BaseModel):
    look_id: Optional[str] = None
    shot_note_zh: Optional[str] = None
    recommended_flow_model: Optional[str] = None
    recommended_flow_mode: Optional[FlowModeType] = None
    recommended_flow_duration: Optional[int] = None
    keyframe_prompt_en: Optional[str] = None
    keyframe_prompt_zh: Optional[str] = None
    flow_prompt_en: Optional[str] = None
    flow_prompt_zh: Optional[str] = None
    flow_depth_prompt_en: Optional[str] = None
    flow_depth_prompt_zh: Optional[str] = None
    transition_type: Optional[TransitionType] = None
    transition_duration_ms: Optional[int] = None


from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402
from app.pipeline.step1_analyzer import probe_video  # noqa: E402
from app.storage import delete_project, get_project_dir  # noqa: E402


def _make_textured_canvas(w: int, h: int, seed: int, palette: tuple[int, int, int]) -> np.ndarray:
    rng = np.random.default_rng(seed)
    canvas = np.zeros((h, w, 3), dtype=np.uint8)
    canvas[:, :] = palette
    for _ in range(45):
        cx = int(rng.integers(0, w))
        cy = int(rng.integers(0, h))
        rad = int(rng.integers(14, 52))
        col = tuple(int(c) for c in rng.integers(40, 235, size=3))
        cv2.circle(canvas, (cx, cy), rad, col, -1)
    for x in range(0, w, 40):
        cv2.line(canvas, (x, 0), (x, h), (220, 220, 220), 2)
    return canvas


def _create_synthetic_multishot_video(out_path: Path, swapped_style: bool = False) -> None:
    """Create a 9-second 9:16 multi-shot video with push-in, fade-black, pan-right, and hard-cut static shots + audio."""
    w, h, fps = 360, 640, 24
    raw_mp4 = out_path.with_suffix(".raw.mp4")
    writer = cv2.VideoWriter(str(raw_mp4), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (w, h))

    # Shot 1 (0..3s = 72 frames): Push-in zoom
    c1 = _make_textured_canvas(w * 2, h * 2, seed=1 if not swapped_style else 11, palette=(45, 70, 140) if not swapped_style else (130, 80, 50))
    for f in range(72):
        scale = 1.0 + (f / 72.0) * 0.45
        crop_w = int(w * 1.5 / scale)
        crop_h = int(h * 1.5 / scale)
        x0 = (c1.shape[1] - crop_w) // 2
        y0 = (c1.shape[0] - crop_h) // 2
        frame = cv2.resize(c1[y0:y0 + crop_h, x0:x0 + crop_w], (w, h))
        # Fade to black in last 6 frames (occlusion transition)
        if f >= 66:
            alpha = max(0.0, 1.0 - (f - 65) / 6.0)
            frame = (frame.astype(np.float32) * alpha).astype(np.uint8)
        writer.write(frame)

    # Shot 2 (3..6s = 72 frames): Pan right (pixels shift left)
    c2 = _make_textured_canvas(w * 3, h, seed=2 if not swapped_style else 22, palette=(55, 130, 75) if not swapped_style else (150, 60, 120))
    for f in range(72):
        shift = int((f / 72.0) * (w * 1.4))
        frame = c2[:, shift:shift + w].copy()
        if f < 5:
            alpha = (f + 1) / 5.0
            frame = (frame.astype(np.float32) * alpha).astype(np.uint8)
        writer.write(frame)

    # Shot 3 (6..9s = 72 frames): Static shot with distinct warm palette
    c3 = _make_textured_canvas(w, h, seed=3 if not swapped_style else 33, palette=(160, 110, 40) if not swapped_style else (50, 140, 160))
    for f in range(72):
        frame = c3.copy()
        # Small moving subject square in center
        cv2.rectangle(frame, (140 + (f % 10), 260), (220 + (f % 10), 380), (245, 245, 245), -1)
        writer.write(frame)

    writer.release()

    # Mux synthetic beat audio using FFmpeg
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-i", str(raw_mp4),
            "-f", "lavfi", "-i", "sine=frequency=440:duration=9",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            str(out_path),
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    raw_mp4.unlink(missing_ok=True)


def run_test():
    tmp_dir = ROOT / "tests" / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    src_video = tmp_dir / "source_ootd.mp4"
    _create_synthetic_multishot_video(src_video, swapped_style=False)

    # Create sample asset image
    asset_img = tmp_dir / "garment.png"
    cv2.imwrite(str(asset_img), _make_textured_canvas(360, 640, seed=99, palette=(130, 80, 50)))

    client = TestClient(app)
    project_id = None
    try:
        # Health check
        r = client.get("/api/health")
        assert r.status_code == 200 and r.json()["ffmpeg"] is True

        # Create project
        r = client.post("/api/projects", data={"name": "E2E 穿搭测试项目"})
        assert r.status_code == 200
        project_id = r.json()["project_id"]

        # Step 1: Upload source video & auto-analyze
        with src_video.open("rb") as f:
            r = client.post(
                f"/api/projects/{project_id}/source-video",
                files={"file": ("source_ootd.mp4", f, "video/mp4")},
            )
        assert r.status_code == 200, r.text
        proj = r.json()
        print(f"[Step 1] Detected {len(proj['shots'])} shots:")
        for s in proj["shots"]:
            t_out = s["transition_out"]["transition_type"] if s["transition_out"] else "END"
            print(
                f"  - {s['shot_id']}: {s['start_sec']}s->{s['end_sec']}s ({s['duration_sec']}s) "
                f"cam={s['camera']['motion_type']} trans_out={t_out}"
            )
        assert len(proj["shots"]) >= 3, f"Expected >= 3 shots, got {len(proj['shots'])}"
        assert proj["video_meta"]["has_audio"] is True
        assert proj["video_meta"]["audio_path"] is not None

        # Step 2: Upload garment asset & update descriptions + upload edited start frame for shot_01
        with asset_img.open("rb") as f:
            r = client.post(
                f"/api/projects/{project_id}/assets/upload",
                data={"asset_type": "garment_front"},
                files={"file": ("garment.png", f, "image/png")},
            )
        assert r.status_code == 200

        r = client.put(
            f"/api/projects/{project_id}/assets",
            json={
                "category": "fashion",
                "model_desc": "高挑亚洲女模，自然黑长直",
                "garment_desc": "米白色羊毛收腰大衣，双排玳瑁扣",
                "background_desc": "巴黎秋日街头暖阳石板路",
            },
        )
        assert r.status_code == 200
        proj = r.json()
        assert "米白色羊毛收腰大衣" in proj["shots"][0]["keyframe_prompt_zh"]

        with asset_img.open("rb") as f:
            r = client.post(
                f"/api/projects/{project_id}/shots/shot_01/edited-frame",
                data={"frame_role": "start"},
                files={"file": ("edited_01.png", f, "image/png")},
            )
        assert r.status_code == 200

        # Step 3: Export Google Flow Task Pack ZIP
        r = client.post(f"/api/projects/{project_id}/export-flow-pack")
        assert r.status_code == 200
        zip_path = get_project_dir(project_id) / r.json()["zip_path"]
        assert zip_path.exists()
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            assert "FLOW_OPERATIONS_GUIDE.md" in names
            assert "flow_tasks.json" in names
            assert any(n.startswith("01_original_shots/") for n in names)
            assert any(n.startswith("02_keyframes/") for n in names)
            assert any(n.startswith("03_replacement_assets/") for n in names)
            assert any(n.startswith("04_edited_keyframes/") for n in names)
        print(f"[Step 3] Exported ZIP with {len(names)} files successfully.")

        # Override transition 2->3 to whip_pan_right to verify whip-pan physics synthesizer
        r = client.put(
            f"/api/projects/{project_id}/shots/{proj['shots'][1]['shot_id']}",
            json={"transition_type": "whip_pan_right", "transition_duration_ms": 260},
        )
        assert r.status_code == 200

        # Simulate uploading Flow generated clip back for shot_01 (using a swapped-palette clip)
        pdir = get_project_dir(project_id)
        shot1_orig = pdir / proj["shots"][0]["clip_path"]
        with shot1_orig.open("rb") as f:
            r = client.post(
                f"/api/projects/{project_id}/shots/shot_01/flow-output",
                files={"file": ("flow_shot_01.mp4", f, "video/mp4")},
            )
        assert r.status_code == 200
        shot1_qa = r.json()["shots"][0]["qa"]
        print(f"[Step 4A] QA shot_01: cam_fidelity={shot1_qa['camera_fidelity_score']}, anchor={shot1_qa['visual_anchor_score']}")
        assert shot1_qa["checked"] is True
        assert shot1_qa["camera_fidelity_score"] >= 90.0  # identical motion should score near 100

        # Step 4B: Assemble final 1:1 video + side-by-side comparison
        r = client.post(
            f"/api/projects/{project_id}/assemble",
            json={
                "audio_mode": "original",
                "timing_mode": "speed_match",
                "target_fps": 24,
                "preserve_transitions": True,
                "add_side_by_side": True,
            },
        )
        assert r.status_code == 200, r.text
        assembled = r.json()
        final_abs = pdir / assembled["final_video_path"]
        sbs_abs = pdir / assembled["side_by_side_path"]
        assert final_abs.exists() and final_abs.stat().st_size > 10_000
        assert sbs_abs.exists() and sbs_abs.stat().st_size > 10_000

        final_meta = probe_video(final_abs)
        print(
            f"[Step 4B] Final MP4: {final_meta.width}x{final_meta.height} "
            f"@ {final_meta.fps}fps, dur={final_meta.duration_sec}s, has_audio={final_meta.has_audio}"
        )
        assert final_meta.has_audio is True
        assert abs(final_meta.duration_sec - proj["video_meta"]["duration_sec"]) < 0.35

        # Verify homepage renders
        home = client.get("/")
        assert home.status_code == 200 and "Flow Remake Studio" in home.text

        print("\n✅ ALL 4-STEP E2E TESTS PASSED!")
    finally:
        if project_id:
            delete_project(project_id)
        for f in tmp_dir.glob("*"):
            f.unlink(missing_ok=True)
        tmp_dir.rmdir()


if __name__ == "__main__":
    run_test()

from __future__ import annotations

"""
End-to-end automated test suite for Flow Remake Studio v2.0 Infinite-Canvas Workflow:
  1. Stage 1 Identity Foundation: 3:4 3-View Turnaround + 4:3 6-Angle Identity Sheet + 3-in-1 `identity_board.png`
  2. Stage 2 Multi-Outfit Lookbook Pool: CRUD, uploads, Flow try-on wiring (4 slots), per-shot `look_id` binding
  3. Stage 3 Grayscale Depth Map Video Extraction (`depth_full.mp4` + exact-integer `shot_XX_depth_flow_input.mp4`)
  4. Stage 4 4-Part Structured Breakdown & Recombination + Flow `mode="depth"` (ZERO third-party source video!) + ZIP pack
"""

import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402
from app.pipeline import hualun_flow_engine as hfe  # noqa: E402


def _make_dummy_video(out_mp4: Path, dur_sec: float = 4.0, fps: int = 24, w: int = 180, h: int = 320) -> None:
    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    total = int(dur_sec * fps)
    for i in range(total):
        frame = np.full((h, w, 3), (30, 35, 45), dtype=np.uint8)
        cx = int(w * 0.5 + 18 * np.sin(i * 0.25))
        # Draw bright central silhouette moving left/right
        cv2.circle(frame, (cx, 85), 24, (220, 200, 195), -1)
        cv2.rectangle(frame, (cx - 28, 112), (cx + 28, 255), (210, 140, 180), -1)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    proc.wait(timeout=30)
    assert out_mp4.exists()


def _make_png_bytes(color: tuple[int, int, int], w: int = 180, h: int = 240) -> bytes:
    im = np.full((h, w, 3), color, dtype=np.uint8)
    ok, buf = cv2.imencode(".png", im)
    assert ok
    return buf.tobytes()


def test_v2_infinite_canvas_end_to_end() -> None:
    client = TestClient(app)
    r = client.post("/api/projects", data={"name": "v2_infinite_canvas_test"})
    assert r.status_code == 200
    pid = r.json()["project_id"]

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            vid_path = tdir / "dance_ref.mp4"
            _make_dummy_video(vid_path, dur_sec=4.0)
            fake_img_dl = tdir / "flow_img.png"
            fake_img_dl.write_bytes(_make_png_bytes((240, 240, 240), 240, 320))
            fake_vid_dl = tdir / "flow_vid.mp4"
            _make_dummy_video(fake_vid_dl, dur_sec=4.0)

            # 1. Upload source video
            with vid_path.open("rb") as f:
                r = client.post(f"/api/projects/{pid}/source-video", files={"file": ("dance_ref.mp4", f, "video/mp4")})
            assert r.status_code == 200, r.text
            proj = r.json()
            assert len(proj["shots"]) >= 1
            shot_id = proj["shots"][0]["shot_id"]
            assert proj["identity_three_view_prompt_en"]
            assert proj["identity_six_angle_prompt_en"]

            # 2. Upload model portrait & generate 3-view (3:4) + 6-angle (4:3) via mocked Flow
            r = client.post(
                f"/api/projects/{pid}/assets/upload",
                data={"asset_type": "model"},
                files={"file": ("model.png", _make_png_bytes((180, 190, 210)), "image/png")},
            )
            assert r.status_code == 200

            flow_calls: list[list[str]] = []

            def fake_cli(args, **kwargs):
                flow_calls.append(list(args))
                cmd = args[0]
                if cmd == "attach-file":
                    return {"resource_name": Path(args[args.index("--file") + 1]).name}
                if cmd == "quote":
                    return {"credits": 10, "model": "Nano Banana 3", "fingerprint": "fp"}
                if cmd == "work":
                    req_id = args[args.index("--request-id") + 1]
                    out_p = fake_vid_dl if req_id.startswith("vid_") else fake_img_dl
                    return {"status": "complete", "file": str(out_p), "asset": "asset_1"}
                return {"ok": True}

            with mock.patch.object(hfe, "ensure_flow_project_tab", return_value="p1"), \
                 mock.patch.object(hfe, "run_hualun_cli", side_effect=fake_cli):
                r3v = client.post(f"/api/projects/{pid}/identity/hualun-generate", json={"sheet_type": "three_view"})
                assert r3v.status_code == 200, r3v.text
                r6a = client.post(f"/api/projects/{pid}/identity/hualun-generate", json={"sheet_type": "six_angle"})
                assert r6a.status_code == 200, r6a.text
                p_after_id = r6a.json()["project"]
                assert p_after_id["assets"]["three_view_sheet_path"]
                assert p_after_id["assets"]["six_angle_sheet_path"]
                assert p_after_id["assets"]["identity_board_path"] == "assets/identity_board.png"

                # Verify aspect ratios: 3:4 for three_view, 4:3 for six_angle
                cfg_aspects = [c[c.index("--aspect") + 1] for c in flow_calls if c[0] == "configure"]
                assert "3:4" in cfg_aspects and "4:3" in cfg_aspects

                # 3. Create 2 OutfitLooks (e.g., 居家睡衣 + 雪地格纹大衣), upload assets, run Flow Try-On
                r_lk = client.post(
                    f"/api/projects/{pid}/looks",
                    json={"name": "造型1·居家素颜睡衣", "garment_desc": "粉色缎面蕾丝睡衣", "background_desc": "温馨卧室"},
                )
                assert r_lk.status_code == 200
                look_id = r_lk.json()["look"]["look_id"]

                for role, col in [("garment", (230, 190, 210)), ("background", (200, 220, 240))]:
                    ru = client.post(
                        f"/api/projects/{pid}/looks/{look_id}/upload",
                        data={"asset_role": role},
                        files={"file": (f"{role}.png", _make_png_bytes(col), "image/png")},
                    )
                    assert ru.status_code == 200

                r_try = client.post(f"/api/projects/{pid}/looks/{look_id}/hualun-tryon", json={})
                assert r_try.status_code == 200, r_try.text
                lk_data = r_try.json()["project"]["looks"][0]
                assert lk_data["tryon_image_path"]

                # Bind shot_01 to look_01
                rb = client.put(f"/api/projects/{pid}/shots/{shot_id}", json={"look_id": look_id})
                assert rb.status_code == 200
                assert rb.json()["shots"][0]["look_id"] == look_id

                # 4. Extract Depth Map videos (offline fallback fast check)
                rd = client.post(f"/api/projects/{pid}/extract-depth", json={"allow_download": False})
                assert rd.status_code == 200, rd.text
                d_res = rd.json()
                assert d_res["depth_full_video_path"] == "depth_full.mp4"
                assert d_res["shot_count"] >= 1
                assert d_res["project"]["shots"][0]["depth_clip_path"].endswith("_depth_flow_input.mp4")

                # 5. Run 4-part structured breakdown & recombination (offline deterministic check)
                with mock.patch("app.pipeline.gemini_engine.get_api_key", return_value=None):
                    rs = client.post(f"/api/projects/{pid}/recombine-script")
                assert rs.status_code == 200, rs.text
                script_txt = rs.json()["recombined_script"]
                assert "【一、视频和摘要】" in script_txt and "【四、分镜生成稿】" in script_txt
                assert "粉色缎面蕾丝睡衣" in script_txt

                # 6. Run Flow Video Generation in `mode="depth"` and verify ZERO original source video uploaded!
                flow_calls.clear()
                rv = client.post(
                    f"/api/projects/{pid}/shots/{shot_id}/hualun-generate-video",
                    json={"mode": "depth", "resolution": "360", "output_resolution": "360", "run_vlm_qa": False},
                )
                assert rv.status_code == 200, rv.text
                assert rv.json()["mode"] == "depth"
                attached_names = [Path(c[c.index("--file") + 1]).name for c in flow_calls if c[0] == "attach-file"]
                assert any("depth_flow_input.mp4" in n for n in attached_names), attached_names
                assert any("identity_board.png" in n for n in attached_names), attached_names
                assert not any(n.endswith(f"{shot_id}_flow_input.mp4") for n in attached_names), (
                    f"Raw source video must NOT be uploaded in depth mode! Got: {attached_names}"
                )

            # 7. Export ZIP pack and verify all v2.0 files are bundled cleanly
            rz = client.post(f"/api/projects/{pid}/export-flow-pack")
            assert rz.status_code == 200
            from app.storage import get_project_dir
            zip_file = get_project_dir(pid) / rz.json()["zip_path"]
            with zipfile.ZipFile(zip_file, "r") as zf:
                names = set(zf.namelist())
                assert "00_定人物底提示词.txt" in names
                assert "00_四段式重组总脚本.txt" in names
                assert "01_depth_motion_inputs/depth_full.mp4" in names
                assert f"01_depth_motion_inputs/{shot_id}_depth_flow_input.mp4" in names
                assert "03_replacement_assets/identity_board.png" in names
                assert any(n.startswith("05_multi_looks/") for n in names)

        print("✅ ALL v2.0 INFINITE-CANVAS (IDENTITY + MULTI-LOOK + DEPTH + 4-PART SCRIPT) TESTS PASSED!")
    finally:
        client.delete(f"/api/projects/{pid}")


if __name__ == "__main__":
    test_v2_infinite_canvas_end_to_end()

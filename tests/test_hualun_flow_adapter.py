from __future__ import annotations

"""
Automated test suite for vendored `hualun-hajimi-flow` + Windows CDP bridge protocol
+ `app/pipeline/hualun_flow_engine.py` credit-guard & FastAPI endpoints.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402
from app.pipeline import hualun_flow_engine as hfe  # noqa: E402


def test_hualun_cli_protocol_with_mock_bridge() -> None:
    """Verify vendored hualun_flow.py speaks the exact HFRESULT stdin/stdout JSON protocol."""
    with tempfile.TemporaryDirectory() as tmp:
        mock_bridge = Path(tmp) / "mock_bridge.py"
        mock_bridge.write_text(
            "import json, sys\n"
            "req = json.loads(sys.stdin.read())\n"
            "if req.get('cmd') == 'tabs':\n"
            "    out = json.dumps({'space': req.get('space'), 'tabs': [{'tab': 'p1', 'title': 'Flow', 'url': 'https://flow.google.com/project/11111111-1111-1111-1111-111111111111', 'active': True}]})\n"
            "    print('HFRESULT ' + json.dumps({'ok': True, 'out': out}))\n"
            "else:\n"
            "    print('HFRESULT ' + json.dumps({'ok': False, 'error': 'unexpected cmd'}))\n",
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["HUALUN_FLOW_BROWSER_CMD"] = f'"{sys.executable}" "{mock_bridge}"'
        env["HUALUN_FLOW_STATE"] = str(Path(tmp) / "state")
        proc = subprocess.run(
            [sys.executable, str(hfe.HUALUN_SCRIPT), "tabs"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        data = json.loads(proc.stdout)
        assert data["tabs"][0]["tab"] == "p1"
        assert "flow.google.com/project/" in data["tabs"][0]["url"]


def test_win_cdp_bridge_graceful_error_when_chrome_closed() -> None:
    """Verify win_cdp_bridge.py always returns valid HFRESULT JSON even when port 9222 is closed."""
    env = dict(os.environ)
    env["HUALUN_CDP_URL"] = "http://127.0.0.1:19999"
    proc = subprocess.run(
        [sys.executable, str(hfe.CDP_BRIDGE_SCRIPT)],
        input=json.dumps({"cmd": "tabs", "space": "test"}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0
    lines = [l for l in proc.stdout.splitlines() if l.startswith("HFRESULT ")]
    assert len(lines) == 1, proc.stdout
    res = json.loads(lines[0][9:])
    assert res["ok"] is False
    assert res["error"]


def test_credit_budget_guard_and_endpoints() -> None:
    """Verify credit-cap guard blocks over-budget quotes and /api/hualun/* endpoints work end-to-end."""
    client = TestClient(app)

    # 1. Status endpoint works cleanly even when browser is closed
    r = client.get("/api/hualun/status")
    assert r.status_code == 200
    body = r.json()
    assert "ready" in body and "message" in body

    # 2. Credit budget guard MUST block if quote.credits > max_credits
    with tempfile.TemporaryDirectory() as tmp:
        pdir = Path(tmp)
        (pdir / "keyframes").mkdir()
        img = np.full((320, 180, 3), 140, dtype=np.uint8)
        cv2.imwrite(str(pdir / "keyframes" / "shot_01_start.png"), img)

        from app.models import ProjectData, ShotInfo

        proj = ProjectData(
            project_id="proj_test_budget",
            name="BudgetTest",
            shots=[
                ShotInfo(
                    index=1,
                    shot_id="shot_01",
                    start_sec=0.0,
                    end_sec=3.0,
                    duration_sec=3.0,
                    start_frame_idx=0,
                    end_frame_idx=72,
                    start_frame_path="keyframes/shot_01_start.png",
                    keyframe_prompt_en="Edit keyframe",
                    flow_prompt_en="Edit video",
                )
            ],
        )

        def fake_cli(args, **kwargs):
            if args[0] == "quote":
                return {"credits": 120, "model": "Nano Banana 3", "selected": ["image 图片"], "fingerprint": "abc"}
            return {"ok": True}

        with mock.patch.object(hfe, "ensure_flow_project_tab", return_value="p1"), \
             mock.patch.object(hfe, "run_hualun_cli", side_effect=fake_cli):
            blocked = False
            try:
                hfe.edit_keyframe_via_hualun(proj, proj.shots[0], pdir, max_credits=20)
            except RuntimeError as e:
                blocked = "点数超出安全上限" in str(e)
            assert blocked, "Credit guard failed to block 120 > 20!"


def test_two_pass_lock_and_multi_asset_binding() -> None:
    """Verify Two-Pass 1:1 Ultra-Lock runs Pass 1 (FG + garment_back) -> Pass 2 (BG) and enforces combined credit cap."""
    with tempfile.TemporaryDirectory() as tmp:
        pdir = Path(tmp)
        for sub in ("shots", "assets", "edited_frames", "flow_outputs"):
            (pdir / sub).mkdir()
        fake_vid = pdir / "shots" / "shot_01_flow_input.mp4"
        fake_vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        fake_p1_out = pdir / "p1_dl.mp4"
        fake_p1_out.write_bytes(b"\x00\x00\x00\x18ftypmp42PASS1")
        fake_p2_out = pdir / "p2_dl.mp4"
        fake_p2_out.write_bytes(b"\x00\x00\x00\x18ftypmp42PASS2")
        img = np.full((160, 90, 3), 150, dtype=np.uint8)
        cv2.imwrite(str(pdir / "edited_frames" / "shot_01_edited_start.png"), img)
        cv2.imwrite(str(pdir / "assets" / "garment_back.jpg"), img)
        cv2.imwrite(str(pdir / "assets" / "background.jpg"), img)

        from app.models import ProjectData, ReplacementAssets, ShotInfo

        proj = ProjectData(
            project_id="proj_test_twopass",
            name="TwoPassTest",
            assets=ReplacementAssets(
                garment_back_path="assets/garment_back.jpg",
                background_image_path="assets/background.jpg",
            ),
            shots=[
                ShotInfo(
                    index=1,
                    shot_id="shot_01",
                    start_sec=0.0,
                    end_sec=3.0,
                    duration_sec=3.0,
                    start_frame_idx=0,
                    end_frame_idx=72,
                    clip_path="shots/shot_01_flow_input.mp4",
                    flow_input_clip_path="shots/shot_01_flow_input.mp4",
                    flow_input_duration_sec=3,
                    edited_start_frame_path="edited_frames/shot_01_edited_start.png",
                    flow_prompt_en="Single pass prompt",
                    flow_pass1_prompt_en="Pass 1 FG only prompt",
                    flow_pass2_prompt_en="Pass 2 BG only prompt",
                )
            ],
        )

        work_calls = []
        attach_calls = []

        def fake_cli(args, **kwargs):
            cmd = args[0]
            if cmd == "attach-file":
                attach_calls.append(Path(args[args.index("--file") + 1]).name)
                return {"resource_name": Path(args[args.index("--file") + 1]).name}
            if cmd == "quote":
                return {"credits": 10, "model": "video-ingredient-locked", "selected": ["videocam 视频"], "fingerprint": "fp"}
            if cmd == "work":
                req_id = args[args.index("--request-id") + 1]
                work_calls.append(req_id)
                out_f = fake_p1_out if "_p1_" in req_id else fake_p2_out
                return {"status": "complete", "file": str(out_f), "asset": f"asset_{len(work_calls)}"}
            return {"ok": True}

        with mock.patch.object(hfe, "ensure_flow_project_tab", return_value="p1"), \
             mock.patch.object(hfe, "run_hualun_cli", side_effect=fake_cli):
            res = hfe.generate_shot_video_via_hualun(
                proj, proj.shots[0], pdir, resolution="360", output_resolution="360", max_credits=25, two_pass=True
            )
            assert res["two_pass"] is True
            assert res["credits"] == 20
            assert len(work_calls) == 2
            assert any("garment_back.jpg" in n for n in attach_calls), f"Missing garment_back in Pass 1: {attach_calls}"
            assert any("background.jpg" in n for n in attach_calls), f"Missing background in Pass 2: {attach_calls}"
            assert (pdir / res["rel_path"]).read_bytes().endswith(b"PASS2")
            assert (pdir / res["pass1_rel_path"]).read_bytes().endswith(b"PASS1")

            # Verify combined credit budget guard blocks Pass 2 when max_credits=15 (10 + 10 > 15)
            blocked_p2 = False
            try:
                hfe.generate_shot_video_via_hualun(
                    proj, proj.shots[0], pdir, resolution="360", output_resolution="360", max_credits=15, two_pass=True
                )
            except RuntimeError as e:
                blocked_p2 = "点数超出安全上限" in str(e)
            assert blocked_p2, "Combined Two-Pass credit guard failed to block Pass 2!"


def test_frames_safe_mode_and_prominent_person_diagnosis() -> None:
    """Verify mode='frames' uploads ONLY edited keyframes (zero source video) and prominent-person errors are translated."""
    with tempfile.TemporaryDirectory() as tmp:
        pdir = Path(tmp)
        (pdir / "edited_frames").mkdir()
        (pdir / "shots").mkdir()
        img = np.full((320, 180, 3), 160, dtype=np.uint8)
        cv2.imwrite(str(pdir / "edited_frames" / "shot_01_edited_start.png"), img)
        (pdir / "shots" / "shot_01_flow_input.mp4").write_bytes(b"fake_source_video")
        fake_out = pdir / "downloaded_flow.mp4"
        fake_out.write_bytes(b"fake_generated_video")

        from app.models import ProjectData, ShotInfo

        proj = ProjectData(
            project_id="proj_test_frames",
            name="FramesSafeTest",
            shots=[
                ShotInfo(
                    index=1,
                    shot_id="shot_01",
                    start_sec=0.0,
                    end_sec=4.0,
                    duration_sec=4.0,
                    start_frame_idx=0,
                    end_frame_idx=96,
                    flow_input_clip_path="shots/shot_01_flow_input.mp4",
                    flow_input_duration_sec=4,
                    edited_start_frame_path="edited_frames/shot_01_edited_start.png",
                    flow_prompt_en="Edit video",
                )
            ],
        )

        recorded_calls: list[list[str]] = []

        def fake_cli(args, **kwargs):
            recorded_calls.append(list(args))
            if args[0] == "quote":
                return {"credits": 20, "model": "Omni 1.2 Flash", "fingerprint": "fp"}
            if args[0] == "work":
                return {"status": "delivered", "file": str(fake_out)}
            return {"ok": True}

        with mock.patch.object(hfe, "ensure_flow_project_tab", return_value="p1"), \
             mock.patch.object(hfe, "run_hualun_cli", side_effect=fake_cli):
            res = hfe.generate_shot_video_via_hualun(
                proj, proj.shots[0], pdir, mode="frames", max_credits=60
            )
            assert res["rel_path"] == "flow_outputs/shot_01_flow.mp4"
            assert res["mode"] == "frames"
            assert (pdir / res["rel_path"]).exists()

        # Verify configure used --mode frames, attach-file used --slot start, and source mp4 was NEVER uploaded
        cfg = [c for c in recorded_calls if c[0] == "configure"][0]
        assert "--mode" in cfg and cfg[cfg.index("--mode") + 1] == "frames"
        attaches = [c for c in recorded_calls if c[0] == "attach-file"]
        assert len(attaches) == 1
        assert attaches[0][attaches[0].index("--slot") + 1] == "start"
        assert "shot_01_edited_start.png" in attaches[0][attaches[0].index("--file") + 1]
        assert not any("shot_01_flow_input.mp4" in " ".join(c) for c in recorded_calls)

        # Verify prominent-person failure JSON is translated to clear Chinese guidance
        fake_proc = mock.Mock(
            returncode=0,
            stdout=json.dumps({
                "status": "failed",
                "reason": "This result was blocked because it may include a prominent person",
            }),
            stderr="",
        )
        with mock.patch("subprocess.run", return_value=fake_proc):
            got_err = ""
            try:
                hfe.run_hualun_cli(["work", "--request-id", "r1"])
            except RuntimeError as e:
                got_err = str(e)
            assert "prominent person" in got_err and "首尾帧模式" in got_err, got_err


if __name__ == "__main__":
    test_hualun_cli_protocol_with_mock_bridge()
    test_win_cdp_bridge_graceful_error_when_chrome_closed()
    test_credit_budget_guard_and_endpoints()
    test_two_pass_lock_and_multi_asset_binding()
    test_frames_safe_mode_and_prominent_person_diagnosis()
    print("✅ ALL HUALUN-FLOW ADAPTER, WINDOWS CDP BRIDGE, TWO-PASS, FRAMES-SAFE & CREDIT-GUARD TESTS PASSED!")

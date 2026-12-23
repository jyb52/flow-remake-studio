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


if __name__ == "__main__":
    test_hualun_cli_protocol_with_mock_bridge()
    test_win_cdp_bridge_graceful_error_when_chrome_closed()
    test_credit_budget_guard_and_endpoints()
    print("✅ ALL HUALUN-FLOW ADAPTER, WINDOWS CDP BRIDGE & CREDIT-GUARD TESTS PASSED!")

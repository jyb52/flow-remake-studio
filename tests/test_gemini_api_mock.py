from __future__ import annotations

import base64
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402
from app.pipeline.gemini_engine import sanitize_error, set_runtime_api_key  # noqa: E402
from app.storage import delete_project, get_project_dir  # noqa: E402
from tests.test_e2e_pipeline import _create_synthetic_multishot_video, _make_textured_canvas  # noqa: E402


def test_gemini_api_endpoints_mocked():
    # 1. Verify error sanitization redacts AQ. and AIza keys
    leaked = "Error 403 at https://generativelanguage.googleapis.com?key=AQ.Ab8RN6J-FakeSecretKey1234567890"
    clean = sanitize_error(leaked)
    assert "FakeSecretKey" not in clean and "[REDACTED" in clean

    tmp_dir = ROOT / "tests" / "_tmp_api"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    src_video = tmp_dir / "src.mp4"
    _create_synthetic_multishot_video(src_video)

    # Prepare dummy PNG bytes and dummy MP4 bytes for mocked SDK responses
    img_arr = _make_textured_canvas(360, 640, seed=77, palette=(120, 90, 60))
    ok, buf = cv2.imencode(".png", img_arr)
    assert ok
    dummy_png_b64 = base64.b64encode(buf.tobytes()).decode("utf-8")
    dummy_mp4_bytes = src_video.read_bytes()

    class _FakeFiles:
        def upload(self, file, config=None):
            return SimpleNamespace(name="files/mock123", uri="https://generativelanguage.googleapis.com/files/mock123", mime_type="video/mp4")

        def get(self, name):
            return SimpleNamespace(
                name=name,
                state=SimpleNamespace(name="ACTIVE"),
                uri=f"https://generativelanguage.googleapis.com/{name}",
                mime_type="video/mp4",
            )

        def download(self, file):
            return dummy_mp4_bytes

    class _FakeInteractions:
        def create(self, **kwargs):
            model = kwargs.get("model", "")
            if "nano-banana" in model:
                return SimpleNamespace(id="int_img", output_image=SimpleNamespace(data=dummy_png_b64, mime_type="image/png"))
            if "omni" in model:
                return SimpleNamespace(id="int_vid", output_video=SimpleNamespace(uri="https://generativelanguage.googleapis.com/files/outvid"))
            return SimpleNamespace(id="int_vlm", output_text="服装版型与颜色一致，人物脸部稳定，无明显穿帮。")

    class _FakeClient:
        def __init__(self, **kwargs):
            self.files = _FakeFiles()
            self.interactions = _FakeInteractions()

    client = TestClient(app)
    project_id = None
    try:
        r = client.post("/api/gemini/config", json={"api_key": "AQ.MockTestKey00000000000000000000", "save_to_local_env": False})
        assert r.status_code == 200 and r.json()["configured"] is True

        r = client.post("/api/projects", data={"name": "API Mock Test"})
        project_id = r.json()["project_id"]

        with src_video.open("rb") as f:
            r = client.post(f"/api/projects/{project_id}/source-video", files={"file": ("src.mp4", f, "video/mp4")})
        assert r.status_code == 200

        with patch("app.pipeline.gemini_engine.genai.Client", _FakeClient):
            r = client.post(
                f"/api/projects/{project_id}/api-run-all",
                json={
                    "image_model": "gemini-nano-banana-3",
                    "image_size": "2K",
                    "resolution": "720p",
                    "run_vlm_qa": True,
                },
            )
            assert r.status_code == 200, r.text
            proj = r.json()
            assert proj["final_video_path"] is not None
            assert proj["side_by_side_path"] is not None
            for s in proj["shots"]:
                assert s["edited_start_frame_path"] is not None
                assert s["generated_clip_path"] is not None
                assert s["qa"]["checked"] is True
                assert "服装版型与颜色一致" in (s["qa"]["vlm_notes"] or "")
            pdir = get_project_dir(project_id)
            assert (pdir / proj["final_video_path"]).exists()
        print("✅ GEMINI API ENGINE MOCK E2E TEST PASSED!")
    finally:
        set_runtime_api_key(None)
        if project_id:
            delete_project(project_id)
        for f in tmp_dir.glob("*"):
            f.unlink(missing_ok=True)
        tmp_dir.rmdir()


if __name__ == "__main__":
    test_gemini_api_endpoints_mocked()

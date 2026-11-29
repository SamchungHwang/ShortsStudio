"""9장: 장면 연결(앞 장면의 마지막 프레임)과 연장. 모델은 부르지 않는다."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from ass import cli
from ass.policy import load_policy
from ass.production import connect, omni_client
from ass.settings import SAMPLE_DIR

MODES = load_policy("generation_modes").data


@pytest.fixture
def project(tmp_path, monkeypatch):
    work = tmp_path / "example"
    shutil.copytree(SAMPLE_DIR, work)
    monkeypatch.setattr(cli, "EXAMPLE_DIR", work)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path / "outputs")
    monkeypatch.setattr(cli, "_setup", lambda: None)
    monkeypatch.setattr(omni_client, "generate", lambda *a, **k: pytest.fail("호출하면 안 된다"))
    return work, tmp_path / "outputs"


def fake_render(out, scene_id, run_id, interaction_id="v1_abc", video=b"v" * 100):
    folder = out / "renders" / "product_intro"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{scene_id}.{run_id}.mp4").write_bytes(video)
    (folder / f"{scene_id}.{run_id}.api_run.json").write_text(json.dumps({
        "run_id": run_id, "scene_id": scene_id, "status": "ok", "mode": "text", "interaction_id": interaction_id,
        "request": {"response_format": {"duration": "15s", "resolution": "720p"}}}), encoding="utf-8")


def test_장면_번호와_run을_읽는다():
    assert connect.parse_from("1") == (1, None)
    assert connect.parse_from("2=20261128-102620") == (2, "20261128-102620")
    with pytest.raises(connect.ConnectError):
        connect.parse_from("앞")


def test_마지막_프레임은_끝에서_1초를_덮어쓰며_뽑는다(tmp_path):
    command = connect.last_frame_command(tmp_path / "a.mp4", tmp_path / "a.jpg")
    assert command[command.index("-sseof") + 1] == "-1" and command[command.index("-update") + 1] == "1"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg 없음")
def test_앞_장면의_마지막_프레임에서_다음_장면을_시작한다(project, capsys, tmp_path):
    work, out = project
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=180x320:rate=24:duration=2", str(clip)], check=True)
    fake_render(out, "serum_s01", "20261129-090000", video=clip.read_bytes())
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--first-frame-from", "1", "--dry-run", "--name", "c"]) == 0
    printed = capsys.readouterr().out
    assert "첫 프레임: 1번 장면 20261129-090000 의 마지막 프레임" in printed and "<FIRST_FRAME>" in printed
    record = json.loads((out / "renders" / "product_intro" / "c.api_run.json").read_text(encoding="utf-8"))
    assert record["mode"] == "image" and record["inputs"][0]["tag"] == "<FIRST_FRAME>"
    assert (out / "renders" / "product_intro" / "frames" / "serum_s01.20261129-090000.last.jpg").is_file()
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--first-frame-from", "2", "--dry-run"]) == 2


def test_앞_장면의_영상이_없으면_막는다(project, capsys):
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--first-frame-from", "1", "--dry-run"]) == 2
    assert capsys.readouterr().out.startswith("[막힘]")


def test_연장은_앞_영상의_interaction_id를_가리키는_요청이다(project, capsys):
    work, out = project
    fake_render(out, "serum_s01", "20261129-090000", interaction_id="v1_first")
    assert cli.main(["render", "--episode", "product_intro", "--scene", "1", "--extend", "--dry-run",
                     "--extend-prompt", "The camera slowly pulls back."]) == 0
    printed = capsys.readouterr().out
    assert "연장 10초" in printed and "연장이 어떻게 청구되는지는 확인하지 못했다" in printed
    folder = out / "renders" / "product_intro" / "extend"
    record = json.loads(next(folder.glob("*.api_run.json")).read_text(encoding="utf-8"))
    assert record["mode"] == "extend" and record["request"]["previous_interaction_id"] == "v1_first"
    assert record["request"]["response_format"]["duration"] == "10s" and record["request"]["response_format"]["resolution"] == "720p"
    assert record["request"]["input"].startswith("Extend this video.") and record["request"]["input"].endswith("pulls back.")
    assert record["inputs"][0]["extends_run"] == "20261129-090000" and record["estimated_cost_usd"] == pytest.approx(0.70)
    assert not list((out / "renders" / "product_intro").glob("*.ext.*"))      # 채점과 조립이 읽는 자리에는 두지 않는다


def test_연장은_3초에서_10초이고_id가_있어야_한다(project, capsys):
    work, out = project
    assert cli.main(["render", "--episode", "product_intro", "--scene", "1", "--extend", "--dry-run"]) == 2
    fake_render(out, "serum_s01", "20261129-090000", interaction_id="")
    assert cli.main(["render", "--episode", "product_intro", "--scene", "1", "--extend", "--dry-run"]) == 2
    assert "interaction id 가 없다" in capsys.readouterr().out
    fake_render(out, "serum_s01", "20261129-090500")
    assert cli.main(["render", "--episode", "product_intro", "--scene", "1", "--extend", "--duration", "15", "--dry-run"]) == 2
    assert cli.main(["render", "--episode", "product_intro", "--scene", "1", "--extend", "20261129-090500", "--duration", "5", "--dry-run"]) == 0
    assert "합계" not in capsys.readouterr().out

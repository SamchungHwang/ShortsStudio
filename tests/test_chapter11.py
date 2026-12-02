"""11장: 자막 입히기, 승인, 업로드. YouTube 는 부르지 않는다."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from ass import cli
from ass import console_model as model
from ass.policy import load_policy
from ass.production import assembler, release
from ass.settings import SAMPLE_DIR

POLICY = load_policy("publish_policy").data
FFMPEG = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg 없음")


@pytest.fixture
def project(tmp_path, monkeypatch):
    work = tmp_path / "example"
    shutil.copytree(SAMPLE_DIR, work)
    monkeypatch.setattr(cli, "EXAMPLE_DIR", work)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path / "outputs")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "_setup", lambda: None)
    monkeypatch.setattr(release, "upload", lambda *a, **k: pytest.fail("올리면 안 된다"))
    return work, tmp_path / "outputs"


def clip(path, seconds=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=180x320:rate=24:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}", "-shortest", "-pix_fmt", "yuv420p", str(path)], check=True)


def finished(out, seconds=45, passed=True):
    """조립해 소리를 입힌 한 편과 그 기록을 흉내 낸다."""
    folder = out / "episodes" / "product_intro"
    clip(folder / "mixed_45s.mp4", seconds)
    (folder / "draft_45s.assembly.json").write_text(json.dumps({
        "clips": [{"scene_id": f"serum_s0{n}", "run_id": f"2026113{n}-100000", "start_s": 0.0, "end_s": seconds / 3,
                   "info": {"height": 1280}} for n in (1, 2, 3)],
        "result": {"duration_s": seconds, "has_audio": True}, "captions_burned": True}), encoding="utf-8")
    quality = out / "quality" / "product_intro"
    quality.mkdir(parents=True)
    for n in (1, 2, 3):
        (quality / f"serum_s0{n}.2026113{n}-100000.quality.json").write_text(json.dumps({
            "status": "ok", "scene_id": f"serum_s0{n}", "run_id": f"2026113{n}-100000",
            "verdict": "pass" if passed or n != 2 else "human_review"}), encoding="utf-8")
    return folder


def test_자막_필터는_파일_이름만_적는다():
    recipe = load_policy("assemble_recipe").data
    text = assembler.caption_filter("draft_45s.srt", recipe)
    assert text.startswith("subtitles=draft_45s.srt:force_style='FontName=Malgun Gothic,FontSize=16,") and "MarginV=70" in text
    assert recipe["captions"]["burn"] is False                      # 4~10장은 입히지 않고 진행했다. 11장에서 켠다


@FFMPEG
def test_자막을_켜면_조립이_그림에_입힌다(project, capsys, monkeypatch):
    work, out = project
    for n, scene in enumerate(("serum_s01", "serum_s02", "serum_s03"), 1):
        clip(out / "renders" / "product_intro" / f"{scene}.2026113{n}-100000.mp4", 15)
        (out / "renders" / "product_intro" / f"{scene}.2026113{n}-100000.api_run.json").write_text(json.dumps({
            "run_id": f"2026113{n}-100000", "scene_id": scene, "status": "ok",
            "request": {"response_format": {"duration": "15s", "resolution": "720p"}}}), encoding="utf-8")
    recipe = load_policy("assemble_recipe")
    recipe.data["captions"].update(burn=True, font="Noto Sans CJK KR")
    real = cli.load_policy
    monkeypatch.setattr(cli, "load_policy", lambda name: recipe if name == "assemble_recipe" else real(name))
    assert cli.main(["assemble", "--episode", "product_intro"]) == 0
    printed = capsys.readouterr().out
    assert "자막을 그림에 입힌다" in printed and "(그림에 입혔다)" in printed
    folder = out / "episodes" / "product_intro"
    manifest = json.loads((folder / "draft_45s.assembly.json").read_text(encoding="utf-8"))
    assert manifest["captions_burned"] is True and any("subtitles=draft_45s.srt" in part for part in manifest["command"])
    assert (folder / "draft_45s.mp4").stat().st_size > 10000


def test_제목과_설명의_한도(project):
    meta = release.metadata(title="오후에 당기는 피부", promise="45초 안에 알려 준다", policy=POLICY)
    assert meta["description"].endswith("생성 AI로 만들었습니다.") and meta["tags"] == ["Shorts"]
    body = release.youtube_body(meta, POLICY)
    assert body["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True}
    assert body["snippet"]["categoryId"] == "26"
    for bad in ("", "가" * 101, "a<b"):
        with pytest.raises(release.ReleaseError):
            release.metadata(title=bad, promise="", policy=POLICY)
    public = json.loads(json.dumps(POLICY))
    public["youtube"]["privacy_status"] = "public"
    with pytest.raises(release.ReleaseError):
        release.youtube_body(meta, public)


@FFMPEG
def test_이름_없이는_점검만_하고_기록하지_않는다(project, capsys):
    work, out = project
    finished(out, passed=False)
    assert cli.main(["approve", "--episode", "product_intro"]) == 0
    printed = capsys.readouterr().out
    assert "[ok  ] 목표 길이" in printed and "[확인] 장면 serum_s02" in printed and "사람 검토" in printed and "기록하지 않았다" in printed
    assert not (out / "release" / "product_intro" / "approval.json").exists()


@FFMPEG
def test_승인은_파일에_묶이고_바뀌면_올리지_않는다(project, capsys, monkeypatch):
    work, out = project
    folder = finished(out)
    assert cli.main(["publish", "--episode", "product_intro"]) == 2
    assert "승인 기록이 없다" in capsys.readouterr().out
    assert cli.main(["publish", "--episode", "product_intro", "--dry-run"]) == 0
    assert '"containsSyntheticMedia": true' in capsys.readouterr().out
    assert cli.main(["approve", "--episode", "product_intro", "--by", "황삼청"]) == 0
    approval = json.loads((out / "release" / "product_intro" / "approval.json").read_text(encoding="utf-8"))
    assert approval["approved_by"] == "황삼청" and approval["sha256"] == release.sha256_file(folder / "mixed_45s.mp4")
    calls = []
    monkeypatch.setattr(release, "upload", lambda video, body, **k: calls.append((video, body, k)) or {"id": "abc123", "status": body["status"], "snippet": {"channelId": "UC1", "channelTitle": "내 채널"}})
    capsys.readouterr()
    assert cli.main(["publish", "--episode", "product_intro"]) == 0
    printed = capsys.readouterr().out
    assert "채널: 내 채널 (UC1)" in printed and "studio.youtube.com/video/abc123/edit" in printed
    assert "올렸다: https://youtu.be/abc123 (private)" in printed and "공개로 바꾸는 것은 YouTube Studio 에서 사람이" in printed
    assert calls[0][1]["status"]["privacyStatus"] == "private" and calls[0][2]["notify"] is False
    manifest = json.loads((out / "release" / "product_intro" / "release_manifest.json").read_text(encoding="utf-8"))
    assert manifest["youtube"]["id"] == "abc123" and len(manifest["scenes"]) == 3 and manifest["approval"]["approved_by"] == "황삼청"
    assert cli.main(["publish", "--episode", "product_intro"]) == 2 and len(calls) == 1      # 같은 파일을 두 번 올리지 않는다
    assert "이미 올렸다" in capsys.readouterr().out
    clip(folder / "mixed_45s.mp4", 44)                                                     # 승인한 뒤에 파일이 바뀌었다
    assert cli.main(["publish", "--episode", "product_intro"]) == 2 and len(calls) == 1
    assert "승인한 뒤에 파일이 바뀌었다" in capsys.readouterr().out


@FFMPEG
def test_막는_점검이_있으면_승인할_수_없다(project, capsys):
    work, out = project
    finished(out, seconds=62)                                                              # 상한 60초를 넘는다
    assert cli.main(["approve", "--episode", "product_intro", "--by", "황삼청"]) == 2
    assert "[막힘] 길이 상한" in capsys.readouterr().out
    assert cli.main(["approve", "--episode", "product_intro", "--reject", "--note", "너무 길다"]) == 0
    assert cli.main(["publish", "--episode", "product_intro"]) == 2
    assert "돌려보낸 기록이다: 너무 길다" in capsys.readouterr().out


@FFMPEG
def test_승인은_제목과_설명도_보여_주고_그것에_묶인다(project, capsys, monkeypatch):
    work, out = project
    finished(out)
    assert cli.main(["approve", "--episode", "product_intro", "--by", "황삼청"]) == 0
    printed = capsys.readouterr().out
    assert "[ok  ] 제목과 설명" in printed and "제목: 오후에 당기는 피부, 수분 세럼 하나로" in printed and "생성 AI로 만들었습니다" in printed
    approval = json.loads((out / "release" / "product_intro" / "approval.json").read_text(encoding="utf-8"))
    assert approval["title"] == "오후에 당기는 피부, 수분 세럼 하나로"
    brief = work / "source_briefs" / "aqua_serum_intro.yaml"                             # 승인한 뒤에 소재 요약의 약속을 고쳤다
    brief.write_text(brief.read_text(encoding="utf-8").replace("45초 안에 알려 준다", "한 번에 알려 준다"), encoding="utf-8")
    assert cli.main(["publish", "--episode", "product_intro"]) == 2
    assert "승인한 뒤에 제목이나 설명이 바뀌었다" in capsys.readouterr().out
    brief.unlink()                                                                         # 소재 요약이 없으면 제목이 없다
    assert cli.main(["approve", "--episode", "product_intro", "--by", "황삼청"]) == 2
    assert "[막힘] 제목과 설명: 제목이 없다" in capsys.readouterr().out
    assert cli.main(["approve", "--episode", "product_intro", "--by", "황삼청", "--title", "세럼 한 병"]) == 0
    calls = []
    monkeypatch.setattr(release, "upload", lambda video, body, **k: calls.append(body) or {"id": "x", "status": {}, "snippet": {}})
    assert cli.main(["publish", "--episode", "product_intro"]) == 0 and calls[0]["snippet"]["title"] == "세럼 한 병"


def test_업로드에_필요한_것이_없으면_무엇이_없는지_말한다(tmp_path):
    with pytest.raises(release.ReleaseError) as exc:
        release.upload(tmp_path / "a.mp4", {}, secrets=tmp_path / "client_secret.json", token=tmp_path / "t.json")
    assert "google-api-python-client" in str(exc.value) or "OAuth 클라이언트 파일이 없다" in str(exc.value)


def test_콘솔은_approve_와_publish_를_돌린다(project):
    work, out = project
    assert model.build_runs("approve", "product_intro", dry_run=False, approved_by="황삼청", example_dir=work) == [
        ["approve", "--episode", "product_intro", "--by", "황삼청"]]
    assert model.build_runs("approve", "product_intro", example_dir=work) == [["approve", "--episode", "product_intro"]]
    assert model.build_runs("publish", "product_intro", example_dir=work) == [["publish", "--episode", "product_intro", "--dry-run"]]
    rows = model.command_files("publish", "product_intro", output_dir=out)
    assert any("approval.json" in r.path for r in rows) and any("release_manifest.json" in r.path for r in rows)

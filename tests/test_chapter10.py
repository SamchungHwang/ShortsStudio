"""10장: 내레이션, 배경 음악, 섞기. 모델은 부르지 않는다. 섞기는 FFmpeg 로 실제로 해 본다."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from ass import cli
from ass import console_model as model
from ass.guards.cost_guard import UnknownPrice, estimate_music_cost, estimate_speech_cost
from ass.policy import load_policy
from ass.production import audio
from ass.settings import SAMPLE_DIR

POLICY = load_policy("audio_policy").data
MODELS = load_policy("models").data
FFMPEG = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg 없음")


@pytest.fixture
def project(tmp_path, monkeypatch):
    work = tmp_path / "example"
    shutil.copytree(SAMPLE_DIR, work)
    monkeypatch.setattr(cli, "EXAMPLE_DIR", work)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path / "outputs")
    monkeypatch.setattr(cli, "_setup", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(audio, "generate", lambda *a, **k: pytest.fail("호출하면 안 된다"))
    monkeypatch.setattr(cli, "estimate_speech_cost",                       # 시험의 기준 정책은 단가를 모르면 막는다. 여기서는 알리고 진행하는 쪽으로 본다
                        lambda seconds, models, allow_secondary=None: estimate_speech_cost(seconds, models, allow_secondary=True))
    return work, tmp_path / "outputs"


def tone(path, seconds, kind="wav"):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", str(path)], check=True)


def assembled(out, seconds=6):
    """조립한 한 편과 그 기록을 흉내 낸다. 장면 셋이 2초씩."""
    folder = out / "episodes" / "product_intro"
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=180x320:rate=24:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}", "-shortest", "-pix_fmt", "yuv420p",
                    str(folder / "draft_45s.mp4")], check=True)
    (folder / "draft_45s.assembly.json").write_text(json.dumps({
        "clips": [{"scene_id": f"serum_s0{n}", "start_s": 0.0, "end_s": seconds / 3} for n in (1, 2, 3)],   # 조립 기록의 실제 꼴
        "result": {"duration_s": seconds, "has_audio": True}}), encoding="utf-8")
    return folder


def fake_generate(calls):
    def generate(request, output_path, **_):
        calls.append(request)
        tone(output_path, 20 if request["model"].startswith("lyria") else 1.5)
        return audio.AudioResult(path=str(output_path), bytes_written=output_path.stat().st_size, elapsed_s=1.0,
                                 interaction_id="v1_a", text="[Intro]\n(instrumental)" if request["model"].startswith("lyria") else None)
    return generate


def test_음성_요청은_글과_말투를_따로_보낸다():
    request = audio.speech_request("모아랩 수분 세럼.", model="gemini-3.8-flash-tts", voice="Kore", style="Calm.")
    content = request["input"][0]["content"][0]
    assert content["text"] == "모아랩 수분 세럼." and content["annotations"] == [{"type": "speech_metadata", "style": "Calm."}]
    assert request["response_format"] == {"type": "audio"} and request["generation_config"] == {"speech_config": [{"voice": "Kore"}]}


def test_음악_프롬프트는_편의_길이와_연주곡_지시를_담는다():
    prompt = audio.music_prompt(POLICY, 45.12)
    assert prompt.startswith("A 45-second") and prompt.endswith("Instrumental only, no vocals.")
    assert audio.music_request(prompt, model="lyria-3.5") == {"model": "lyria-3.5", "input": prompt, "response_format": {"type": "audio"}}


def test_단가(monkeypatch):
    assert estimate_music_cost("full", MODELS) == 0.08 and estimate_music_cost("clip", MODELS) == 0.04
    assert estimate_speech_cost(45, MODELS, allow_secondary=True) == pytest.approx(0.0203, abs=1e-4)
    with pytest.raises(UnknownPrice):
        estimate_speech_cost(45, MODELS, allow_secondary=False)


def test_줄은_구간에서_나오고_글이_바뀌면_키가_바뀐다(project):
    scenes = cli._load_episode("product_intro")
    lines = audio.narration_lines(scenes, POLICY, "gemini-3.8-flash-tts")
    assert len(lines) == 9 and lines[0].id == "serum_s01_b0" and lines[0].slot_s == 3 and lines[0].chars == 12
    assert audio.line_key("가", "Kore", "s", "m") != audio.line_key("나", "Kore", "s", "m")
    audio.place(lines, {"serum_s01": 0.0, "serum_s02": 15.04, "serum_s03": 30.08})
    assert lines[3].at_s == 15.04 and lines[4].at_s == 19.04
    lines[0].duration_s, lines[1].duration_s = 3.5, 2.0
    assert lines[0].over_s == 0.5 and lines[1].over_s == 0 and audio.chars_per_second(lines[:2]) == round(30 / 5.5, 2)


def test_voice_요청만_확인(project, capsys):
    work, out = project
    assert cli.main(["voice", "--episode", "product_intro", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "내레이션 9줄 가운데 새로 만들 것 9줄" in printed and "공식 가격표로 확인하지 못했다" in printed and '"speech_metadata"' in printed
    record = json.loads(next((out / "audio" / "product_intro").glob("voice.*.api_run.json")).read_text(encoding="utf-8"))
    assert record["status"] == "dry_run" and record["mode"] == "speech" and len(record["inputs"]) == 9


@FFMPEG
def test_voice_는_줄마다_만들고_같은_줄은_다시_만들지_않고_섞는다(project, capsys, monkeypatch):
    work, out = project
    folder = assembled(out)
    calls = []
    monkeypatch.setattr(audio, "generate", fake_generate(calls))
    assert cli.main(["voice", "--episode", "product_intro"]) == 0
    printed = capsys.readouterr().out
    assert len(calls) == 9 and "읽은 빠르기: 1초에" in printed and "저장:" in printed
    assert "조립한 한 편이 없다" not in printed
    mixed = json.loads((folder / "mixed_45s.mix.json").read_text(encoding="utf-8"))
    assert len(mixed["narration"]) == 9 and mixed["music"] is None and mixed["narration"][3]["at_s"] == 2.0
    assert audio.duration_of(folder / "mixed_45s.mp4") == pytest.approx(6, abs=0.2)
    assert cli.main(["voice", "--episode", "product_intro"]) == 0                     # 그대로면 부르지 않는다
    assert len(calls) == 9 and "새로 만들 것 0줄" in capsys.readouterr().out
    scene = work / "episodes" / "product_intro" / "scene_02_solution.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace("모아랩 수분 세럼.", "모아랩 아쿠아 세럼."), encoding="utf-8")
    assert cli.main(["voice", "--episode", "product_intro", "--scene", "2"]) == 0      # 고친 줄만
    assert len(calls) == 10 and calls[-1]["input"][0]["content"][0]["text"] == "모아랩 아쿠아 세럼."
    rows = [r for r in __import__("ass.ledger", fromlist=["x"]).collect(out, "product_intro") if r.status == "ok"]
    assert [r.attempts for r in rows] == [9, 1]


@FFMPEG
def test_music_은_한_곡을_만들어_편의_길이로_잘라_섞는다(project, capsys, monkeypatch):
    work, out = project
    folder = assembled(out)
    calls = []
    monkeypatch.setattr(audio, "generate", fake_generate(calls))
    assert cli.main(["music", "--episode", "product_intro", "--dry-run"]) == 0 and not calls
    assert cli.main(["music", "--episode", "product_intro"]) == 0
    printed = capsys.readouterr().out
    assert calls[0]["model"] == "lyria-3.5" and calls[0]["input"].startswith("A 6-second")
    assert "추정 $0.08" in printed and "모델이 함께 돌려준 글" in printed and "저장:" in printed
    mixed = json.loads((folder / "mixed_45s.mix.json").read_text(encoding="utf-8"))
    assert mixed["music"]["kind"] == "full" and mixed["narration"] == []
    assert audio.duration_of(folder / "mixed_45s.mp4") == pytest.approx(6, abs=0.2)   # 20초 곡을 6초에서 잘랐다
    run_id = json.loads((out / "audio" / "product_intro" / "music.json").read_text(encoding="utf-8"))["run_id"]
    record = out / "audio" / "product_intro" / f"music.{run_id}.api_run.json"      # 요청만 확인의 기록이 아니라 실제 곡의 기록
    record.rename(record.with_name("x.json"))                                          # 기록이 없는 음악은 섞지 않는다
    assert cli.main(["music", "--episode", "product_intro", "--mix-only"]) == 0
    assert "음악 출처 통제" in capsys.readouterr().out


def test_조립한_한_편이_없으면_소리만_만들어_둔다(project, capsys, monkeypatch):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg 없음")
    work, out = project
    monkeypatch.setattr(audio, "generate", fake_generate([]))
    assert cli.main(["voice", "--episode", "product_intro", "--scene", "1"]) == 0
    assert "조립한 한 편이 없다" in capsys.readouterr().out and len(list((out / "audio" / "product_intro" / "voice").glob("*.wav"))) == 3


def test_조립_기록의_꼴은_조립기가_쓰는_것과_같다():
    from ass.production.assembler import Clip, ClipInfo
    dumped = Clip(scene_id="s", path="a.mp4", start_s=0.0, end_s=15.04,
                  info=ClipInfo(duration_s=15.04, width=720, height=1280, fps=24, has_audio=True)).model_dump()
    assert "start_s" in dumped and "end_s" in dumped and "used_s" not in dumped     # 섞기는 start_s, end_s 로 자리를 셈한다


def test_섞는_명령은_그림을_다시_만들지_않는다(tmp_path):
    line = audio.Line(id="a", scene_id="s", start_s=0, end_s=3, text="가", path="a.wav", at_s=15.04)
    command = audio.mix_command(tmp_path / "d.mp4", True, [line], tmp_path / "m.mp3", tmp_path / "o.mp4", 45.12, POLICY,
                                load_policy("assemble_recipe").data)
    graph = command[command.index("-filter_complex") + 1]
    assert command[command.index("-c:v") + 1] == "copy" and "adelay=15040:all=1" in graph and "volume=-22dB[m]" in graph
    assert "afade=t=out:st=43.12:d=2" in graph and "amix=inputs=3" in graph
    with pytest.raises(audio.AudioError):
        audio.mix_command(tmp_path / "d.mp4", True, [], None, tmp_path / "o.mp4", 45, POLICY, load_policy("assemble_recipe").data)


def test_단가를_모르면_voice_는_막힌다(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path / "outputs")
    monkeypatch.setattr(cli, "_setup", lambda: None)
    assert cli.main(["voice", "--episode", "product_intro", "--dry-run"]) == 2
    assert capsys.readouterr().out.startswith("[막힘] 음성 모델의 단가가 확인되지 않았다")


def test_콘솔은_voice_와_music_을_돌린다(project):
    work, out = project
    assert "voice" in model.RUNNABLE and "music" in model.RUNNABLE
    assert model.build_runs("voice", "product_intro", "2", example_dir=work) == [["voice", "--episode", "product_intro", "--scene", "2", "--dry-run"]]
    assert model.build_runs("music", "product_intro", dry_run=False, example_dir=work) == [["music", "--episode", "product_intro"]]
    assert model.paid_estimate("music", "product_intro", dry_run=False, example_dir=work) == 0.08
    rows = model.command_files("voice", "product_intro", example_dir=work, output_dir=out)
    assert any("mixed_45s.mp4" in r.path for r in rows) and any("audio_policy.yaml" in r.path for r in rows)

"""8장: 시안 변주, 초안 채점과 판정, 최종 해상도로 올리기. 모델은 부르지 않는다."""
from __future__ import annotations

import json
import shutil

import pytest

from ass import cli
from ass.guards.cost_guard import UnknownPrice, estimate_video_cost
from ass.policy import load_policy
from ass.production import omni_client, quality, text_client
from ass.settings import SAMPLE_DIR

POLICY = load_policy("quality_policy").data
MODELS = load_policy("models").data
ITEMS = quality.items_for(POLICY, True)


def answer(**marks):
    return {"items": [{"id": i["id"], "mark": marks.get(i["id"], "ok"), "seen_ko": "본 것이다.", "at_s": 3} for i in ITEMS],
            "overall_ko": "전체로 본 것이다."}


def test_제품이_없는_장면은_제품_항목을_묻지_않는다():
    assert [i["id"] for i in quality.items_for(POLICY, False)] == ["spec_match", "fact_match", "constraints", "technical"]
    assert len(ITEMS) == 7
    schema = quality.response_schema(ITEMS)
    assert schema["properties"]["items"]["items"]["properties"]["mark"]["enum"] == ["ok", "minor", "fail", "unsure"]


def test_판정은_정책의_규칙으로_낸다():
    assert quality.judge(answer(), ITEMS, POLICY).verdict == "pass"
    one = quality.judge(answer(product_color="minor"), ITEMS, POLICY)
    assert one.verdict == "pass" and one.reasons == ["제품 색: 조금 어긋났다"]
    assert quality.judge(answer(product_color="minor", technical="minor"), ITEMS, POLICY).verdict == "redraft"
    assert quality.judge(answer(product_label="fail"), ITEMS, POLICY).verdict == "redraft"
    for item in ("fact_match", "constraints"):                     # 사실과 얼굴은 고치기 전에 사람이 본다
        assert quality.judge(answer(**{item: "fail"}), ITEMS, POLICY).verdict == "human_review"
    assert quality.judge(answer(product_label="unsure"), ITEMS, POLICY).verdict == "human_review"
    rival = quality.judge(answer(), ITEMS, POLICY, has_competitor=True)
    assert rival.verdict == "human_review" and rival.reasons == ["타사 제품이 나오는 장면이다"]


def test_답이_모자라면_통과시키지_않는다():
    assert quality.judge(None, ITEMS, POLICY).verdict == "human_review"
    short = answer()
    short["items"] = short["items"][:3] + [{"id": "technical", "mark": "great"}]
    judged = quality.judge(short, ITEMS, POLICY)
    assert judged.verdict == "human_review" and "화면 결함: 답이 없거나 읽을 수 없다" in judged.reasons
    assert [i.mark for i in judged.items][3:] == ["unsure"] * 4
    assert quality.judge(answer(), ITEMS, POLICY).items[0].at_s is None      # ok 에는 시각을 남기지 않는다


def test_요청에_영상과_레퍼런스가_들어가고_기록에는_본문이_남지_않는다(tmp_path):
    video, image = tmp_path / "v.mp4", tmp_path / "r.jpg"
    video.write_bytes(b"video")
    image.write_bytes(b"image")
    request = quality.build_request("p", video, [image], model="gemini-3.8-flash", system_instruction="s", temperature=0.0,
                                    schema=quality.response_schema(ITEMS))
    assert [p["type"] for p in request["input"]] == ["video", "image", "text"]
    assert request["input"][0]["mime_type"] == "video/mp4" and request["response_format"]["type"] == "object"
    summary = json.dumps(quality.summarize_request(request))
    assert "base64_chars" in summary and '"data"' not in summary
    assert "response_format" not in quality.build_request("p", video, [], model="m", system_instruction="s", temperature=0, schema=None)


def test_확인하지_못한_단가는_정책이_허락할_때만_2차_자료로_어림한다():
    with pytest.raises(UnknownPrice, match="on_unknown_price"):
        estimate_video_cost(15, "360p", MODELS)
    assert estimate_video_cost(15, "360p", MODELS, allow_secondary=True) == pytest.approx(0.345)
    assert estimate_video_cost(15, "1080p", MODELS, allow_secondary=True) == pytest.approx(1.56)
    assert estimate_video_cost(15, "720p", MODELS) == pytest.approx(1.05)


# ---------------------------------------------------------------- 명령
@pytest.fixture
def project(tmp_path, monkeypatch):
    work = tmp_path / "example"
    shutil.copytree(SAMPLE_DIR, work)
    monkeypatch.setattr(cli, "EXAMPLE_DIR", work)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path / "outputs")
    monkeypatch.setattr(cli, "_setup", lambda: None)
    monkeypatch.setattr(omni_client, "generate", lambda *a, **k: pytest.fail("호출하면 안 된다"))
    return work, tmp_path / "outputs"


def fake_render(out, episode, scene_id, run_id, mode="text", variant=None, resolution="720p"):
    folder = out / "renders" / episode
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{scene_id}.{run_id}.mp4").write_bytes(b"v" * 1000)
    (folder / f"{scene_id}.{run_id}.api_run.json").write_text(json.dumps({
        "run_id": run_id, "scene_id": scene_id, "status": "ok", "mode": mode, "variant": variant,
        "request": {"response_format": {"duration": "15s", "resolution": resolution}}}), encoding="utf-8")


def test_시안은_프롬프트_끝에_한_줄을_붙인_다른_요청이다(project, capsys):
    work, out = project
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--dry-run"]) == 0
    base = json.loads(sorted((out / "renders" / "product_intro").glob("*.json"))[-1].read_text(encoding="utf-8"))
    capsys.readouterr()
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--variant", "warm", "--dry-run", "--name", "w"]) == 0
    printed = capsys.readouterr().out
    assert "시안: warm(따뜻한 오후)" in printed and printed.rstrip().split("\n")[-3].startswith("Lighting and mood for this take")
    warm = json.loads((out / "renders" / "product_intro" / "w.api_run.json").read_text(encoding="utf-8"))
    assert warm["variant"] == "warm" and warm["prompt_sha256"] != base["prompt_sha256"] and base["variant"] is None
    assert "draft_variants" in warm["policy_hashes"] and "draft_variants" not in base["policy_hashes"]
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--variant", "neon", "--dry-run"]) == 2
    capsys.readouterr()
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--resolution", "360p", "--dry-run"]) == 2
    printed = capsys.readouterr().out
    assert printed.startswith("[막힘] 360p 단가가 확인되지 않았다") and "on_unknown_price" in printed


def test_채점은_표시를_받아_판정하고_채점표를_쓴다(project, monkeypatch, capsys):
    work, out = project
    assert cli.main(["score", "--episode", "product_intro"]) == 2            # 초안이 없다
    fake_render(out, "product_intro", "serum_s02", "20261126-1")
    fake_render(out, "product_intro", "serum_s02", "20261126-2", variant="warm")
    fake_render(out, "watering_plants", "plant_s01", "20261126-3")
    monkeypatch.setattr(text_client, "generate", lambda *a, **k: pytest.fail("호출하면 안 된다"))
    assert cli.main(["score", "--episode", "product_intro", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert printed.count("--- 보내는 글 ---") == 2 and "- product_label:" in printed and "외형을 적은 글과만 견준다" in printed
    assert "- 용량 30ml" in printed and not (out / "quality").exists()
    assert cli.main(["score", "--episode", "watering_plants", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "product_shape" not in printed and "- spec_match:" in printed

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = []

    def fake(request, **_):
        seen.append(request)
        marks = {} if len(seen) == 1 else {"product_label": "fail"}
        return text_client.TextResult(text="```json\n" + json.dumps(answer(**marks), ensure_ascii=False) + "\n```", elapsed_s=4.2,
                                      interaction_id="i1", usage={"total_input_tokens": 5200, "total_output_tokens": 300,
                                                                  "total_thought_tokens": 100})
    monkeypatch.setattr(text_client, "generate", fake)
    assert cli.main(["score", "--episode", "product_intro"]) == 0
    printed = capsys.readouterr().out
    assert "판정: 통과" in printed and "판정: 다시 뽑기 — 라벨 글자: 어긋났다" in printed and "토큰 입력 5200" in printed
    assert "본 생성이 통과한 장면으로 조립하려면: ass assemble --episode product_intro --pick 2=20261126-1" in printed
    assert seen[0]["input"][0]["type"] == "video" and seen[0]["response_format"]["required"] == ["items", "overall_ko"]
    folder = out / "quality" / "product_intro"
    doc = json.loads((folder / "serum_s02.20261126-2.quality.json").read_text(encoding="utf-8"))
    assert doc["verdict"] == "redraft" and doc["variant"] == "warm" and '"data"' not in json.dumps(doc["request"])
    report = (folder / "quality_report.md").read_text(encoding="utf-8")
    assert "| serum_s02 | 20261126-2 | text | warm | 다시 뽑기 | 라벨 글자: 어긋났다 |" in report and "사람이 본 것: " in report
    (folder / "quality_report.md").write_text("사람이 적었다", encoding="utf-8")
    assert cli.main(["score", "--episode", "product_intro", "--scene", "2"]) == 0
    assert (folder / "quality_report.md").read_text(encoding="utf-8") == "사람이 적었다"
    monkeypatch.setattr(text_client, "generate", lambda *a, **k: text_client.TextResult(text="미안하지만 모르겠다", elapsed_s=1.0))
    assert cli.main(["score", "--episode", "product_intro", "--scene", "2"]) == 0
    assert "판정: 사람 검토 — 모델의 답을 읽지 못했다" in capsys.readouterr().out


def test_콘솔에서_채점을_실행한다():
    from ass import console_model as m

    assert m.build_runs("score", "product_intro", dry_run=True) == [["score", "--episode", "product_intro", "--dry-run"]]
    assert m.build_runs("score", "product_intro", scene="2", dry_run=False) == [["score", "--episode", "product_intro", "--scene", "2"]]
    assert "score" in cli.available_commands()


def test_편에_쌓인_추정_비용이_상한을_넘으면_생성을_막는다(project, monkeypatch, capsys):
    work, out = project
    folder = out / "renders" / "product_intro"
    folder.mkdir(parents=True)
    for n in range(14):                                              # 15초 초안 14번, 추정 $14.70
        (folder / f"serum_s02.r{n:02d}.api_run.json").write_text(json.dumps({
            "run_id": f"r{n:02d}", "purpose": "t", "episode": "product_intro", "scene_id": "serum_s02", "model": "m", "request": {},
            "status": "ok", "attempts": 1, "estimated_cost_usd": 1.05}), encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--variant", "warm"]) == 3
    assert "이 편의 예산 상한을 넘는다. 지금까지 추정 $14.70 + 이번 $1.05 > 상한 $15.00" in capsys.readouterr().out
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--dry-run"]) == 0     # 요청만 확인은 된다


# ---------------------------------------------------------------- 초안 360p, 본 생성 720p
@pytest.fixture
def two_stage(monkeypatch):
    """8장에서 사람이 바꾼 두 줄: 초안 360p, 단가를 모르면 경고만."""
    from ass.policy import policy_loader

    base = policy_loader.load_yaml

    def changed(path):
        data = base(path)
        if str(path).endswith("production_spec.yaml"):
            data["shot"]["draft_resolution"] = "360p"
        if str(path).endswith("budget_policy.yaml"):
            data["on_unknown_price"] = "warn"
        return data
    monkeypatch.setattr(policy_loader, "load_yaml", changed)


def test_초안은_360p로_뽑고_통과한_장면만_720p로_본_생성한다(project, two_stage, monkeypatch, capsys):
    work, out = project
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--dry-run", "--name", "d"]) == 0
    printed = capsys.readouterr().out
    assert "| 360p |" in printed and "추정 $0.34" in printed and "360p 의 단가는 공식 문서로 확인하지 못했다" in printed
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--final", "--dry-run"]) == 3
    assert "채점에서 통과한 초안이 없다" in capsys.readouterr().out

    fake_render(out, "product_intro", "serum_s02", "20261127-1", mode="reference", variant="warm", resolution="360p")
    assert cli.main(["score", "--episode", "product_intro", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "360p 초안이다. 묻지 않는 항목: 라벨 글자" in printed and "- product_label:" not in printed and "- product_color:" in printed
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    six = [i for i in ITEMS if i["id"] != "product_label"]
    monkeypatch.setattr(text_client, "generate", lambda request, **_: text_client.TextResult(
        text=json.dumps({"items": [{"id": i["id"], "mark": "ok", "seen_ko": "본 것이다."} for i in six], "overall_ko": ""}), elapsed_s=1.0))
    assert cli.main(["score", "--episode", "product_intro"]) == 0
    printed = capsys.readouterr().out
    assert "판정: 통과" in printed and "초안이 통과한 장면: 2번 — 본 생성(720p)으로 다시 뽑는다" in printed and "조립하려면" not in printed

    from ass.production import reference_sheet as rs
    recipe = load_policy("reference_sheet").data
    folder = rs.reference_dir("moalab_aqua_serum", recipe, work)
    folder.mkdir(parents=True, exist_ok=True)
    images = []
    for view in ("front", "three_quarter", "label"):
        (folder / f"{view}.jpg").write_bytes(view.encode())
        images.append({"view": view, "file": f"reference/{view}.jpg"})
    rs.manifest_path("moalab_aqua_serum", recipe, work).write_text(json.dumps({"images": images}), encoding="utf-8")
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--final", "--dry-run", "--name", "f"]) == 0
    printed = capsys.readouterr().out
    assert "| 720p |" in printed and "추정 $1.05" in printed and "본 생성: 통과한 초안 20261127-1 과 같은 요청을 720p 로" in printed
    record = json.loads((out / "renders" / "product_intro" / "f.api_run.json").read_text(encoding="utf-8"))
    assert record["mode"] == "reference" and record["variant"] == "warm"       # 통과한 초안의 모드와 시안을 따른다
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--final", "--variant", "base", "--dry-run"]) == 3
    assert "시안 base 로 통과한 초안이 없다" in capsys.readouterr().out          # 고른 시안으로 통과한 것이 있어야 한다
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--final", "--variant", "warm", "--dry-run"]) == 0
    assert cli.main(["render", "--episode", "product_intro", "--scene", "2", "--variant", "base", "--dry-run", "--name", "b"]) == 0
    assert json.loads((out / "renders" / "product_intro" / "b.api_run.json").read_text(encoding="utf-8"))["variant"] is None


def test_조립은_본_생성_해상도의_영상만_쓴다(tmp_path):
    from ass.production import assembler

    fake_render(tmp_path, "e", "s01", "r1", resolution="720p")
    fake_render(tmp_path, "e", "s01", "r2", resolution="360p")
    fake_render(tmp_path, "e", "s02", "r3", resolution="360p")
    folder = tmp_path / "renders" / "e"
    assert assembler.find_render(folder, "s01", None, "720p")[1] == "r1"          # 더 최근의 360p 초안을 건너뛴다
    assert assembler.find_render(folder, "s01")[1] == "r2"                        # 해상도를 주지 않으면 예전처럼 가장 최근 것
    assert assembler.find_render(folder, "s01", "r2", "720p")[1] == "r2"          # 사람이 직접 고르면 쓴다
    with pytest.raises(assembler.AssembleError, match="720p 로 뽑은 영상이 없다. 초안만 1개"):
        assembler.find_render(folder, "s02", None, "720p")


def test_콘솔의_본_생성은_final을_붙인다():
    from ass import console_model as m

    assert m.build_runs("render", "product_intro", scene="2", dry_run=False, mode="reference", final=True) == [
        ["render", "--episode", "product_intro", "--scene", "2", "--final", "--variant", "base"]]
    assert m.build_runs("render", "product_intro", scene="2", dry_run=False, variant="warm") == [
        ["render", "--episode", "product_intro", "--scene", "2", "--variant", "warm"]]
    assert m.build_runs("render", "product_intro", scene="2", dry_run=False, variant="warm", final=True)[0][-3:] == ["--final", "--variant", "warm"]
    assert m.variant_of(m.variant_labels()["studio"]) == "studio" and m.variant_of("?") == "base"
    assert m.paid_estimate("render", "product_intro", "2", dry_run=False, final=True) == 1.05

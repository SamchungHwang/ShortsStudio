"""ass — ASS(Automated Shorts Studio)의 명령줄 진입점.

지금 있는 명령은 map, stack, compile, render, assemble, cost, bible, sheet 와 화면으로 같은 일을 하는 console 이다. 나머지 명령은 해당 장에서 추가한다
(전체 목록과 상태는 `ass map`, README, 시스템 정의서 6절).

    ass doctor                       # 환경 점검. 첫 호출 전에 빠진 것을 찾는다
    ass console                      # 콘솔(화면). 아래 명령을 화면에서 실행한다
    ass map                          # 여섯 단계 공정 지도와 명령의 상태
    ass stack                        # 기술 스택과 확인 상태
    ass compile                      # 장면 사양 → 프롬프트·내레이션 대본. 비용 없음
    ass render --dry-run             # 첫 호출의 요청 확인. 비용 없음
    ass render --scene 1             # 15초 한 장면 생성
    ass render --prompt "..." --duration 5 --name first_render   # 장면 사양 없이 프롬프트 한 줄로
    ass assemble                     # 세 장면을 이어 붙여 초안 한 편으로. 비용 없음
    ass bible                        # 제품 바이블 점검. 비용 없음
    ass sheet --dry-run              # 레퍼런스 시트 계획. 비용 없음
    ass sheet                        # 레퍼런스 시트 후보 만들기 (Nano Banana)
    ass sheet --select v001 --by 이름   # 사람이 고른 후보를 기록한다
    ass cost                         # 실행 기록을 모아 비용 장부와 오류 기록을 만든다
    ass brief --episode 편 --owner-confirmed    # 원문 → 소재 요약 초안 (글 모델)
    ass script --episode 편                     # 소재 요약 → 장면 사양 초안 (글 모델)
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import json
import os
import sys
from datetime import datetime

from ass import __version__
from ass.guards.cost_guard import BudgetExceeded, BudgetGuard, UnknownPrice, estimate_image_cost, estimate_music_cost, estimate_speech_cost, estimate_text_cost, estimate_token_cost, estimate_video_cost, video_price_is_secondary
from ass.policy import load_policy
from ass import ledger
from ass.production import (assembler, audio, release, bible_lint, connect, consistency, drafting, gen_mode, quality, image_client, omni_client, reference_sheet, retry, reuse,
                            text_client)
from ass.production.claims_guard import ClaimsGuard
from ass.production.grammar import check_grammar, storyboard_markdown
from ass.production.product_bible import load_product_bible
from ass.production.run_record import RunRecord
from ass.production.scene_compiler import CompileError, compile_scene
from ass.production.scene_spec import check_episode, load_scene
from ass.settings import EXAMPLE_DIR, OUTPUT_DIR, ROOT, load_yaml
from ass.workflow import check_workflow, load_workflow, render_markdown, render_stack, render_text


def _setup() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:  # python-dotenv 없이도 환경 변수로 실행할 수 있다
        pass
    if hasattr(sys.stdout, "reconfigure"):  # Windows 콘솔에서 한글이 깨지지 않게
        sys.stdout.reconfigure(encoding="utf-8")


def _run_budget_usd(budget_policy: dict) -> float:
    override = os.environ.get("ASS_RUN_BUDGET_USD", "").strip()
    return float(override) if override else float(budget_policy["run_budget_usd"])


def _load_episode(episode: str):
    folder = EXAMPLE_DIR / "episodes" / episode
    paths = sorted(folder.glob("scene_*.yaml"))
    if not paths:
        raise SystemExit(f"장면 사양이 없다: {folder}")
    return [load_scene(p) for p in paths]


def cmd_map(args: argparse.Namespace) -> int:
    """여섯 단계 공정 지도를 보여 준다. --write 를 주면 docs/workflow_map.md 를 만든다."""
    workflow = load_workflow()
    models = load_policy("models").data
    problems = check_workflow(workflow, models)
    for problem in problems:
        print(f"[공정 지도] {problem}")
    available = available_commands()
    print(render_text(workflow, available, models))
    if args.write:
        path = ROOT / "docs" / "workflow_map.md"
        path.write_text(render_markdown(workflow, available, models), encoding="utf-8")
        print(f"저장: {path}")
    return 1 if problems else 0


def cmd_stack(args: argparse.Namespace) -> int:
    """기술 스택을 확인된 것과 확인되지 않은 것으로 나눠 보여 준다."""
    print(render_stack(load_policy("models").data), end="")
    return 0


def cmd_console(args: argparse.Namespace) -> int:
    """콘솔(화면)을 연다. 콘솔은 이 파일의 명령들을 대신 실행한다."""
    try:
        from ass import console
    except ImportError as exc:      # tkinter 가 빠진 Python
        print(f"콘솔을 열 수 없다: {exc}\n"
              "tkinter 가 포함된 Python 이 필요하다. 명령줄에서는 ass map, ass compile, ass render 를 그대로 쓸 수 있다.")
        return 5
    return console.main(available_commands())


def cmd_compile(args: argparse.Namespace) -> int:
    """장면 사양을 영어 프롬프트와 내레이션 대본으로 컴파일한다. API를 호출하지 않는다."""
    spec = load_policy("production_spec")
    models = load_policy("models")
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    scenes = _load_episode(args.episode)

    problems = check_episode(scenes, spec.data)
    for problem in problems:
        print(f"[형식·길이 정책] {problem}")
    notes = check_grammar(scenes, spec.data)
    for note in notes:
        print(f"[주의]{note}")

    resolution = spec.data["shot"]["draft_resolution"]
    out_dir = OUTPUT_DIR / "compiled" / args.episode
    out_dir.mkdir(parents=True, exist_ok=True)
    total = 0.0
    for scene in scenes:
        compiled = compile_scene(scene, bible, spec.data)
        (out_dir / f"{scene.scene_id}.prompt.txt").write_text(compiled.prompt + "\n", encoding="utf-8")
        (out_dir / f"{scene.scene_id}.compiled.json").write_text(
            json.dumps(compiled.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        try:
            cost = estimate_video_cost(scene.duration_s, resolution, models.data)
            total += cost
            cost_text = f"${cost:.2f}"
        except UnknownPrice:
            cost_text = "단가 미확인"
        print(f"\n=== {scene.scene_id} ({scene.duration_s}초, {resolution}, 추정 {cost_text}) ===")
        print(compiled.prompt)
        if compiled.narration:
            print(f"--- 내레이션 ({compiled.narration_mode}) ---")
            for line in compiled.narration:
                caption = f"  [자막: {line.caption}]" if line.caption else ""
                print(f"[{line.start_s}-{line.end_s}s] {line.text}{caption}")
        if compiled.needs_human_approval:
            print("!! 타사 제품이 나온다. 생성 전에 사람 승인이 필요하다.")

    print(f"\n장면 {len(scenes)}개, 생성 길이 합 {sum(s.duration_s for s in scenes)}초, "
          f"초안 1회 추정 비용 ${total:.2f} ({resolution})")
    title = promise = ""
    brief_path = EXAMPLE_DIR / "source_briefs" / f"{scenes[0].episode_id}.yaml"
    if brief_path.is_file():        # 소재 요약이 있으면 제목과 약속을 설계표 머리에 적는다
        from ass.production.source_brief import load_source_brief

        brief = load_source_brief(brief_path)
        title, promise = brief.title_ko, brief.promise_ko
    (out_dir / "storyboard.md").write_text(
        storyboard_markdown(scenes, spec.data, title=title, promise=promise), encoding="utf-8")
    if notes:
        print(f"문법 주의 {len(notes)}건. 막지는 않는다. 장면 설계표에서 확인한다.")
    print(f"policy_hash  production_spec={spec.policy_hash}  models={models.policy_hash}")
    print(f"저장: {out_dir} (프롬프트, 내레이션 대본, storyboard.md)")
    return 1 if problems else 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """환경을 점검한다. --write 를 주면 docs/setup.md 로 남긴다."""
    from ass import doctor

    checks = doctor.run_checks()
    print(doctor.render_text(checks))
    if args.write:
        path = ROOT / "docs" / "setup.md"
        path.write_text(doctor.render_markdown(checks), encoding="utf-8")
        print(f"저장: {path}")
    return 1 if any(c.status == "fail" for c in checks) else 0


def cmd_render(args: argparse.Namespace) -> int:
    """장면 하나를 Gemini Omni Flash로 생성하고 실행 기록(api_run.json)을 남긴다.

    --prompt 를 주면 장면 사양 없이 프롬프트 한 줄로 생성한다(2장의 첫 호출). 이때도 표현 가드와 비용 가드를 지난다.
    """
    spec = load_policy("production_spec")
    models = load_policy("models")
    budget = load_policy("budget_policy")

    if args.prompt:
        if args.duration is None:
            raise SystemExit("--prompt 로 생성할 때는 --duration 을 함께 준다")
        violations = ClaimsGuard().find(args.prompt, "prompt")
        if violations:
            print("[막힘] 제품 표현 가드 위반: " + ", ".join(f"'{v.term}' [{v.category}]" for v in violations))
            return 4
        prompt, label = args.prompt, "prompt"
        prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        duration, aspect, episode = args.duration, args.aspect or spec.data["shot"]["aspect_ratio"], "adhoc"
    else:
        bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
        scenes = _load_episode(args.episode)
        if not 1 <= args.scene <= len(scenes):
            raise SystemExit(f"--scene 은 1~{len(scenes)} 이어야 한다")
        scene = scenes[args.scene - 1]
        compiled = compile_scene(scene, bible, spec.data)
        if compiled.needs_human_approval and not args.dry_run and not (args.approved_by or "").strip():
            print("[막힘] 타사 제품이 나오는 장면이다. 남의 제품의 모습을 만들어 영상에 넣는 일은 사람이 승인한다. "
                  "승인하는 사람의 이름을 --approved-by 로 적는다. 콘솔에서는 실행할 때 이름을 묻는다.")
            return 3
        prompt, prompt_sha, label = compiled.prompt, compiled.prompt_sha256, scene.scene_id
        duration, aspect, episode = args.duration or scene.duration_s, args.aspect or scene.aspect_ratio, args.episode

    if getattr(args, "extend", None):
        if args.prompt:
            print("[막힘] --extend 는 장면 사양으로 생성한 영상에 쓴다 (--prompt 와 함께 쓰지 않는다)")
            return 2
        return _render_extend(args, scene, spec, models, budget)
    if getattr(args, "first_frame_from", None):                    # 앞 장면의 마지막 프레임에서 시작한다 (9장)
        if args.prompt:
            print("[막힘] --first-frame-from 은 장면 사양으로 생성할 때 쓴다")
            return 2
        try:
            number, run = connect.parse_from(args.first_frame_from)
            if not 1 <= number <= len(scenes) or number == args.scene:
                raise connect.ConnectError(f"--first-frame-from 은 이 편의 다른 장면 번호다 (1~{len(scenes)})")
            if args.mode not in (None, "image", "frames"):
                raise connect.ConnectError("앞 장면의 마지막 프레임에서 시작하는 장면은 첫 프레임 모드로 뽑는다. --mode 를 빼거나 image 로 준다")
            wanted = spec.data["shot"]["final_resolution"] if getattr(args, "final", False) and not run else None
            try:                                                   # 본 생성은 앞 장면의 본 생성에서 프레임을 뽑는다
                source, source_run = assembler.find_render(OUTPUT_DIR / "renders" / episode, scenes[number - 1].scene_id, run, wanted)
            except assembler.AssembleError:
                if not wanted:
                    raise
                raise connect.ConnectError(f"{number}번 장면의 본 생성({wanted})이 없다. 앞 장면부터 본 생성한다. "
                                           f"초안의 프레임으로 이으려면 --first-frame-from {number}=<run_id> 로 적는다")
            frames = load_policy("generation_modes").data["connect"]["frames_dir"]
            args.first_frame = str(connect.extract_last_frame(
                source, OUTPUT_DIR / "renders" / episode / frames / f"{scenes[number - 1].scene_id}.{source_run}.last.jpg"))
        except (connect.ConnectError, assembler.AssembleError) as exc:
            print(f"[막힘] {exc}")
            return 2
        args.mode = args.mode or "image"
        print(f"첫 프레임: {number}번 장면 {source_run} 의 마지막 프레임 → {args.first_frame}")

    final_from = None
    if getattr(args, "final", False) and not args.prompt:          # 본 생성은 채점에서 통과한 초안이 있는 장면만
        scored = [d for (sid, _), d in sorted(quality.latest(OUTPUT_DIR / "quality" / episode).items())
                  if sid == label and d["verdict"] == "pass"]
        if not scored:
            print(f"[막힘] {label}: 채점에서 통과한 초안이 없다. 본 생성은 통과한 장면만 한다. "
                  f"먼저 ass score --episode {episode} --scene {args.scene}. 사람이 보고 그대로 뽑으려면 --final 대신 "
                  f"--resolution {spec.data['shot']['final_resolution']} 를 쓴다.")
            return 3
        asked = (getattr(args, "variant", None) or "").strip()
        if asked:                                                  # 시안을 적었으면 그 시안으로 통과한 초안에서 본 생성한다
            scored = [d for d in scored if (d.get("variant") or "base") == asked]
            if not scored:
                print(f"[막힘] {label}: 시안 {asked} 로 통과한 초안이 없다. 채점표에서 통과한 시안을 확인한다.")
                return 3
        final_from = scored[-1]
        if not args.mode and final_from.get("mode"):
            args.mode = final_from["mode"]                         # 통과한 초안과 같은 모드, 같은 시안으로 뽑는다
    modes = load_policy("generation_modes")
    mode = args.mode or modes.data["default_mode"]
    try:
        gen = gen_mode.plan(
            mode, prompt, modes.data,
            products=None if args.prompt else [bible.get(pid) for pid in scene.products],
            sheet_recipe=None if args.prompt else load_policy("reference_sheet").data,
            project_dir=None if args.prompt else EXAMPLE_DIR,
            views=[v.strip() for v in (args.views or "").split(",") if v.strip()] or None,
            first_frame=args.first_frame, last_frame=args.last_frame)
    except gen_mode.ModeError as exc:
        print(f"[막힘] {exc}")
        return 2
    if mode != "text":                     # 글만 모드의 프롬프트와 해시는 4장과 한 글자도 다르지 않다
        prompt, prompt_sha = gen.prompt, gen.prompt_sha256

    variants = load_policy("draft_variants")
    variant = (getattr(args, "variant", None) or "").strip() or None
    if variant == "base":                  # 기본 시안을 분명히 가리키는 이름. 줄을 붙이지 않는다
        variant = None
    elif final_from and not variant:
        variant = final_from.get("variant") or None
    if variant:
        if variant not in variants.data["variants"]:
            print(f"[막힘] 없는 시안: {variant}. 있는 것: {', '.join(variants.data['variants'])} (configs/draft_variants.yaml)")
            return 2
        line = variants.data["variants"][variant]["line_en"]
        prompt = f"{prompt}\n{line}"          # 대본은 그대로, 빛과 분위기만 다른 요청이 된다
        prompt_sha = hashlib.sha256(f"{prompt_sha}\n{line}".encode("utf-8")).hexdigest()

    resolution = args.resolution or spec.data["shot"]["draft_resolution"]
    if getattr(args, "final", False):
        resolution = args.resolution or spec.data["shot"]["final_resolution"]
    model_id = models.data["video"]["id"]
    request = omni_client.build_request(
        prompt, model=model_id, duration_s=duration,
        aspect_ratio=aspect, resolution=resolution, delivery=args.delivery,
        image_paths=gen.image_paths() or None, task=gen.task,
    )
    try:
        cost = estimate_video_cost(duration, resolution, models.data,
                                   allow_secondary=budget.data.get("on_unknown_price") == "warn")
    except UnknownPrice as exc:            # 단가를 모르면 요청만 확인도 하지 않고 여기서 멈춘다
        print(f"[막힘] {exc}")
        return 2
    guard = BudgetGuard(_run_budget_usd(budget.data))
    if cost > guard.cap_usd:        # 호출하기 전에, 요청만 확인할 때도 막는다
        guard.charge(cost, f"{label} {duration}초 {resolution}")

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = args.name or f"{label}.{run_id}"
    out_dir = OUTPUT_DIR / "renders" / episode
    record = RunRecord(
        run_id=run_id,
        purpose=f"ass render {episode} {label}",
        episode=episode,
        scene_id=None if args.prompt else label,
        model=model_id,
        request=omni_client.summarize_request(request),
        prompt_sha256=prompt_sha,
        policy_hashes={p.name: p.policy_hash for p in (spec, models, budget, modes) + ((variants,) if variant else ())},
        estimated_cost_usd=cost, mode=mode, inputs=gen.summary(),
        approved_by=(args.approved_by or "").strip() or None, variant=variant,
    )

    shown_mode = "" if mode == "text" else f"모드 {mode}({gen.name_ko}) | "     # 글만 모드의 출력은 4장과 같게 둔다
    print(f"모델 {model_id} | {duration}초 | {resolution} | {aspect} | {shown_mode}추정 ${cost:.2f} "
          f"(실행 예산 ${guard.cap_usd:.2f})")
    if video_price_is_secondary(resolution, models.data):
        print(f"  {resolution} 의 단가는 공식 문서로 확인하지 못했다. 추정은 2차 자료의 값으로 셈했다.")
    if final_from:
        print(f"  본 생성: 통과한 초안 {final_from['run_id']} 과 같은 요청을 {resolution} 로 다시 뽑는다. 다른 영상이 나온다. 다시 채점한다.")
    if variant:
        print(f"  시안: {variant}({variants.data['variants'][variant]['name_ko']}). 프롬프트 끝에 한 줄이 붙는다.")
    if record.approved_by:
        print(f"타사 제품이 나오는 장면 · 승인: {record.approved_by}")
    for item in gen.images:
        what = f"{item.product_id} · {item.view}" if item.product_id else "직접 준 이미지"
        print(f"  {item.tag} ← {Path(item.path).name} ({what}) sha256 {item.sha256[:12]}")
    if gen.images:
        print("  추정에는 영상 값만 들어 있다. 함께 보내는 이미지가 따로 청구되는지는 확인하지 못했다.")
    print(prompt)

    record_path = out_dir / f"{stem}.api_run.json"
    if args.dry_run:
        record.status = "dry_run"
        print(f"\n[dry-run] 호출하지 않았다. 기록: {record.save(record_path)}")
        return 0

    if not os.environ.get("GEMINI_API_KEY"):
        print("\nGEMINI_API_KEY 가 없다. .env.example 을 .env 로 복사해 키를 넣는다. ass doctor 로 확인한다.")
        return 2

    spent = ledger.summarize(ledger.collect(OUTPUT_DIR, episode))
    episode_cap = float(os.environ.get("ASS_EPISODE_BUDGET_USD", "").strip() or budget.data["episode_budget_usd"])
    used = spent.ok_usd + spent.failed_usd
    if episode != "adhoc" and used + cost > episode_cap:      # 실행 1회가 아니라 편에 쌓인 추정 비용으로 막는다 (8.5절)
        print(f"\n[막힘] 이 편의 예산 상한을 넘는다. 지금까지 추정 ${used:.2f} + 이번 ${cost:.2f} > 상한 ${episode_cap:.2f} "
              "(configs/budget_policy.yaml 의 episode_budget_usd). 장부는 ass cost 로 본다. 상한을 올리는 것은 사람이 정한다.")
        return 3

    retry_policy = load_policy("retry_policy").data
    api_version = models.data["video"].get("api_version", omni_client.DEFAULT_API_VERSION)
    record.notes = f"api_version={api_version}"

    def before_attempt(attempt: int) -> None:   # 시도할 때마다 추정 비용을 예산에서 뺀다
        guard.charge(cost, f"{label} {duration}초 {resolution} ({attempt}번째 시도)")
        record.attempts = attempt

    def on_retry(attempt: int, exc: BaseException, wait: float) -> None:
        print(f"\n{attempt}번째 시도 실패: {type(exc).__name__}: {exc}")
        print(f"{wait:.0f}초 뒤에 다시 시도한다 (남은 실행 예산 ${guard.remaining_usd:.2f})", flush=True)

    try:
        result, record.attempt_errors = retry.call_with_retry(
            lambda: omni_client.generate(request, out_dir / f"{stem}.mp4", api_version=api_version),
            retry_policy, before_attempt=before_attempt, on_retry=on_retry)
    except Exception as exc:  # 실패도 기록으로 남긴다 ('자주 나는 오류' 상자의 재료)
        record.status = "error"
        record.error = f"{type(exc).__name__}: {exc}"
        record.attempt_errors = list(getattr(exc, "attempt_errors", []))
        hint = omni_client.explain_error(exc)
        if hint:
            record.notes = f"{record.notes}; {hint}" if record.notes else hint
        print(f"\n실패: {record.error}")
        if hint:
            print(f"조치: {hint}")
        print(f"기록: {record.save(record_path)}")
        return 1

    record.interaction_id = result.interaction_id
    record.output_path = result.video_path
    record.elapsed_s = result.elapsed_s
    print(f"\n저장: {result.video_path} ({result.bytes_written / 1e6:.1f}MB, {result.elapsed_s}초 소요)")
    print(f"interaction id: {result.interaction_id}")
    print(f"기록: {record.save(record_path)}")
    return 0


def _render_extend(args: argparse.Namespace, scene, spec, models, budget) -> int:
    """생성한 장면의 뒤를 이어 붙인다 (9장). 결과는 renders/<편>/extend/ 에 둔다. 채점과 조립은 이 자리를 읽지 않는다."""
    modes = load_policy("generation_modes")
    conf = modes.data["extend"]
    episode, label = args.episode, scene.scene_id
    rows = [r for r in consistency.collect(OUTPUT_DIR / "renders" / episode, latest_only=False) if r.scene_id == label]
    if args.extend != "latest":
        rows = [r for r in rows if r.run_id == args.extend]
    if not rows:
        print(f"[막힘] {label}: 연장할 영상이 없다{'' if args.extend == 'latest' else ' (run ' + args.extend + ')'}. 먼저 장면을 생성한다.")
        return 2
    row = rows[-1]
    if not row.interaction_id:
        print(f"[막힘] {label} {row.run_id}: 실행 기록에 interaction id 가 없다. 다른 프로젝트에서 가져온 영상은 연장할 수 없다.")
        return 2
    seconds = args.duration or conf["default_s"]
    try:
        connect.check_seconds(seconds, modes.data)
    except connect.ConnectError as exc:
        print(f"[막힘] {exc}")
        return 2
    prompt = connect.extend_prompt(modes.data, args.extend_prompt)
    violations = ClaimsGuard().find(prompt, "prompt")
    if violations:
        print("[막힘] 제품 표현 가드 위반: " + ", ".join(f"'{v.term}' [{v.category}]" for v in violations))
        return 4
    resolution = args.resolution or row.resolution or spec.data["shot"]["draft_resolution"]
    model_id = models.data["video"]["id"]
    request = omni_client.build_request(
        prompt, model=model_id, duration_s=seconds, aspect_ratio=args.aspect or scene.aspect_ratio,
        resolution=resolution, delivery=args.delivery, previous_interaction_id=row.interaction_id)
    try:
        cost = estimate_video_cost(seconds, resolution, models.data,
                                   allow_secondary=budget.data.get("on_unknown_price") == "warn")
    except UnknownPrice as exc:
        print(f"[막힘] {exc}")
        return 2
    guard = BudgetGuard(_run_budget_usd(budget.data))
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = args.name or f"{label}.{row.run_id}.ext.{run_id}"
    out_dir = OUTPUT_DIR / "renders" / episode / conf["dir"]
    record = RunRecord(
        run_id=run_id, purpose=f"ass render {episode} {label} extend", episode=episode, scene_id=label, model=model_id,
        request=omni_client.summarize_request(request), prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        policy_hashes={p.name: p.policy_hash for p in (spec, models, budget, modes)},
        estimated_cost_usd=cost, mode="extend",
        inputs=[{"extends_run": row.run_id, "extends_interaction_id": row.interaction_id, "source_s": row.duration_s}],
    )
    total = row.duration_s + seconds
    print(f"모델 {model_id} | 연장 {seconds}초 | {resolution} | 앞 영상 {label} {row.run_id} ({row.duration_s:.0f}초) | "
          f"추정 ${cost:.2f} (실행 예산 ${guard.cap_usd:.2f})")
    print("  추정은 이어 붙이는 길이만 셈했다. 연장이 어떻게 청구되는지는 확인하지 못했다.")
    if video_price_is_secondary(resolution, models.data):
        print(f"  {resolution} 의 단가는 공식 문서로 확인하지 못했다. 추정은 2차 자료의 값으로 셈했다.")
    if total > conf["max_total_s_doc"]:
        print(f"  합계 {total:.0f}초는 가이드의 상한 {conf['max_total_s_doc']}초를 넘는다. 막지 않는다. 거절되면 기록에 남는다.")
    print(prompt)
    record_path = out_dir / f"{stem}.api_run.json"
    if args.dry_run:
        record.status = "dry_run"
        print(f"\n[dry-run] 호출하지 않았다. 기록: {record.save(record_path)}")
        return 0
    if not os.environ.get("GEMINI_API_KEY"):
        print("\nGEMINI_API_KEY 가 없다. .env.example 을 .env 로 복사해 키를 넣는다. ass doctor 로 확인한다.")
        return 2
    api_version = models.data["video"].get("api_version", omni_client.DEFAULT_API_VERSION)
    record.notes = f"api_version={api_version}"
    try:                                   # 연장은 다시 시도하지 않는다. 한 번 부르고 결과를 그대로 적는다
        guard.charge(cost, f"{label} 연장 {seconds}초 {resolution}")
        record.attempts = 1
        result = omni_client.generate(request, out_dir / f"{stem}.mp4", api_version=api_version)
    except Exception as exc:
        record.status = "error"
        record.error = f"{type(exc).__name__}: {exc}"
        print(f"\n실패: {record.error}")
        hint = omni_client.explain_error(exc)
        if hint:
            print(f"조치: {hint}")
        print(f"기록: {record.save(record_path)}")
        return 1
    record.interaction_id, record.output_path, record.elapsed_s = result.interaction_id, result.video_path, result.elapsed_s
    print(f"\n저장: {result.video_path} ({result.bytes_written / 1e6:.1f}MB, {result.elapsed_s}초 소요)")
    try:                                   # 돌아온 것이 이어 붙인 전체인지 새로 만든 부분인지는 길이로 안다
        info = assembler.probe(Path(result.video_path))
        record.notes += f"; returned_s={info.duration_s:.2f} {info.width}x{info.height}"
        print(f"돌아온 영상의 길이: {info.duration_s:.2f}초, {info.width}x{info.height} "
              f"(앞 영상 {row.duration_s:.0f}초 + 요청 {seconds}초 = {total:.0f}초)")
    except assembler.AssembleError as exc:
        print(f"길이를 재지 못했다: {exc}")
    print(f"interaction id: {result.interaction_id}")
    print(f"기록: {record.save(record_path)}")
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    """초안을 글 모델에게 보여 주고 항목마다 표시를 받아, 정책의 규칙으로 통과·다시 뽑기·사람 검토를 판정한다."""
    from ass.production import text_client

    policy, models, budget = load_policy("quality_policy"), load_policy("models"), load_policy("budget_policy")
    spec, recipe = load_policy("production_spec"), load_policy("reference_sheet").data
    conf = policy.data["score"]
    names = policy.data["verdict"]["names_ko"]
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    scenes = _load_episode(args.episode)
    by_id = {s.scene_id: s for s in scenes}
    rows = consistency.collect(OUTPUT_DIR / "renders" / args.episode, latest_only=not args.all)
    if args.scene:
        if not 1 <= args.scene <= len(scenes):
            raise SystemExit(f"--scene 은 1~{len(scenes)} 이어야 한다")
        rows = [r for r in rows if r.scene_id == scenes[args.scene - 1].scene_id]
    rows = [r for r in rows if r.scene_id in by_id]
    if not rows:
        print(f"[막힘] 채점할 초안이 없다: {OUTPUT_DIR / 'renders' / args.episode}. 먼저 단계 “4. 장면 생성”을 실행한다.")
        return 2
    out_dir = OUTPUT_DIR / "quality" / args.episode
    guard = BudgetGuard(_run_budget_usd(budget.data))
    model_id = models.data["text"].get("id")
    code = 0
    for row in rows:
        scene = by_id[row.scene_id]
        products = [bible.get(pid) for pid in scene.products]
        items = quality.items_for(policy.data, bool(products))
        low = conf.get("low_resolution") or {}
        skipped_items = [i["name_ko"] for i in items if i["id"] in low.get("skip_items", [])] if row.resolution in low.get("resolutions", []) else []
        if skipped_items:
            items = [i for i in items if i["id"] not in low["skip_items"]]
        images, notes, tag = [], [], 1
        for product in products:
            manifest = reference_sheet.manifest_path(product.id, recipe, EXAMPLE_DIR)
            listed = {i["view"]: i["file"] for i in json.loads(manifest.read_text(encoding="utf-8")).get("images", [])} if manifest.is_file() else {}
            mine = [manifest.parent / listed[v] for v in conf["reference_views"] if v in listed and (manifest.parent / listed[v]).is_file()]
            if mine:
                notes.append(f"Images {tag}-{tag + len(mine) - 1} after the video are reference images of {product.name_en}.")
                images += mine
                tag += len(mine)
        facts = {}
        for product in products:
            used = {e for beat in scene.beats for e in beat.evidence}
            facts.update({f.id: f.text_ko for f in product.facts if f.id in used})
        fmt = spec.data["formats"].get(scene.format, {}) if isinstance(spec.data.get("formats"), dict) else {}
        exclusions = list(fmt.get("exclusions_en") or spec.data.get("exclusions_en") or []) + list(scene.exclusions_en)
        prompt = quality.build_prompt(scene, products, facts, items, notes, exclusions)
        size_mb = Path(row.video).stat().st_size / 1e6
        tokens = {"input": int(row.duration_s * conf["video_tokens_per_second"] + len(images) * conf["image_tokens_each"]
                               + len(prompt) + len(conf["system"])), "output": int(conf["output_tokens_ceiling"])}
        cost = estimate_token_cost(tokens, models.data)
        print(f"\n{row.scene_id} · {row.run_id} · {row.mode}{' · 시안 ' + row.variant if row.variant else ''} | 모델 {model_id} | "
              f"영상 {size_mb:.1f}MB + 레퍼런스 {len(images)}장 | 어림 상한 ${cost:.4f} (실행 예산 ${guard.cap_usd:.2f})")
        if not images and products:
            print("  이 제품의 고른 레퍼런스가 없다. 외형을 적은 글과만 견준다.")
        if skipped_items:
            print(f"  {row.resolution} 초안이다. 묻지 않는 항목: {', '.join(skipped_items)} (본 생성에서 묻는다)")
        if size_mb > float(conf["max_video_mb"]):
            print(f"  [막힘] 영상이 {conf['max_video_mb']}MB 를 넘는다. 요청에 직접 넣을 수 없다.")
            code = 2
            continue
        doc = {"scene_id": row.scene_id, "run_id": row.run_id, "video": row.video, "mode": row.mode, "variant": row.variant or None,
               "resolution": row.resolution or None, "model": model_id, "items_asked": [i["id"] for i in items], "references": [Path(p).name for p in images],
               "estimated_cost_usd": cost, "policy_hash": policy.policy_hash,
               "created_at": datetime.now().isoformat(timespec="seconds")}
        target = out_dir / f"{row.scene_id}.{row.run_id}.quality.json"
        if args.dry_run:
            print("--- 지시 ---")
            print(conf["system"].strip())
            print("--- 보내는 글 ---")
            print(prompt)
            continue
        if not os.environ.get("GEMINI_API_KEY"):
            print("\nGEMINI_API_KEY 가 없다. .env.example 을 .env 로 복사해 키를 넣는다. ass doctor 로 확인한다.")
            return 2
        guard.charge(cost, f"{row.scene_id} 채점")
        request = quality.build_request(prompt, row.video, images, model=model_id, system_instruction=conf["system"],
                                        temperature=conf["temperature"],
                                        schema=quality.response_schema(items) if conf.get("use_response_format") else None)
        doc["request"] = quality.summarize_request(request)
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            result = text_client.generate(request)
        except Exception as exc:
            doc.update(status="error", error=f"{type(exc).__name__}: {exc}")
            target.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  실패: {doc['error']}\n  기록: {target}")
            code = 1
            continue
        try:
            answer = text_client.parse_json(result.text)
        except text_client.DraftParseError as exc:
            answer = None
            doc["parse_error"] = str(exc)
        judged = quality.judge(answer, items, policy.data, has_competitor=any(not p.is_own for p in products))
        counts = text_client.token_counts(result.usage)
        doc.update(status="ok", verdict=judged.verdict, reasons=judged.reasons, items=[i.model_dump() for i in judged.items],
                   overall_ko=judged.overall_ko, raw_answer=result.text, usage=result.usage, elapsed_s=result.elapsed_s,
                   interaction_id=result.interaction_id,
                   reestimated_cost_usd=estimate_token_cost(counts, models.data) if counts else None)
        target.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        for item in judged.items:
            at = "" if item.at_s is None else f" ({item.at_s:g}초)"
            print(f"  {item.mark:<6} {item.name_ko}{at}: {item.seen_ko}")
        print(f"  판정: {names[judged.verdict]}" + (f" — {'; '.join(judged.reasons)}" if judged.reasons else ""))
        if counts:
            print(f"  {result.elapsed_s}초 · 토큰 입력 {counts['input']} 출력 {counts['output']} 사고 {counts['thought']} · "
                  f"다시 어림 ${doc['reestimated_cost_usd']:.4f}")
    if args.dry_run:
        print("\n[dry-run] 호출하지 않았다.")
        return code
    docs = sorted(quality.latest(out_dir).values(), key=lambda d: (d["scene_id"], d["run_id"]))
    if docs:
        report = out_dir / "quality_report.md"
        if report.is_file() and "사람이 본 것: \n" not in report.read_text(encoding="utf-8"):     # 사람이 적은 것은 지우지 않는다
            report = out_dir / f"quality_report.{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
        report.write_text(quality.report_markdown(args.episode, docs, policy.data), encoding="utf-8")
        print(f"\n채점표: {report}")
        print("판정은 모델이 본 것에 규칙을 댄 것이다. 통과는 조립에 쓸 후보라는 뜻이고, 공개는 사람이 승인한다.")
        order = [sc.scene_id for sc in scenes]
        final_res = spec.data["shot"]["final_resolution"]
        is_final = lambda d: (d.get("resolution") or final_res) == final_res        # 해상도 기록이 없으면 본 생성으로 본다
        ready = {d["scene_id"]: d["run_id"] for d in docs if d["verdict"] == "pass" and is_final(d)}
        drafts = {d["scene_id"] for d in docs if d["verdict"] == "pass" and not is_final(d)} - set(ready)
        if drafts:
            numbers = " ".join(str(order.index(sid) + 1) for sid in sorted(drafts, key=order.index))
            print(f"초안이 통과한 장면: {numbers}번 — 본 생성({final_res})으로 다시 뽑는다: ass render --episode {args.episode} --scene N --final")
        if ready:
            picks = " ".join(f"--pick {order.index(sid) + 1}={run}" for sid, run in sorted(ready.items(), key=lambda x: order.index(x[0])))
            print(f"본 생성이 통과한 장면으로 조립하려면: ass assemble --episode {args.episode} {picks}")
        waiting = [sid for sid in order if sid in {d["scene_id"] for d in docs} and sid not in ready and sid not in drafts]
        if waiting:
            print(f"통과한 것이 없는 장면: {', '.join(waiting)} — 다시 뽑기는 채점표의 “모델이 본 것”을 읽고 장면 사양을 고칠지 "
                  "정한 뒤 다시 뽑는다. 사람 검토는 사람이 영상을 보고 쓸지 정한다.")
    return code


def cmd_reuse(args: argparse.Namespace) -> int:
    """다른 프로젝트(기본: 견본)에서 같은 프롬프트로 이미 만든 영상을 가져온다. 비용 없음."""
    from ass import settings

    source = args.source
    if source == settings.PROJECT:
        print(f"[막힘] 지금 프로젝트({source})에서 가져올 수는 없다. --from 에 다른 프로젝트나 sample 을 적는다.")
        return 4
    if source != settings.SAMPLE_NAME and source not in settings.list_projects():
        print(f"[막힘] 없는 프로젝트: {source}")
        return 4
    _, source_outputs = settings.project_paths(source)
    spec = load_policy("production_spec")
    models = load_policy("models")
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    scenes = _load_episode(args.episode)
    resolution = spec.data["shot"]["draft_resolution"]
    model_id = models.data["video"]["id"]
    target_dir = OUTPUT_DIR / "renders" / args.episode
    brought, saved = 0, 0.0
    print(f"{source} 에서 같은 프롬프트로 만든 영상을 찾는다 ({source_outputs / 'renders'})")
    for n, scene in enumerate(scenes, 1):
        compiled = compile_scene(scene, bible, spec.data)
        request = omni_client.build_request(compiled.prompt, model=model_id, duration_s=scene.duration_s,
                                            aspect_ratio=scene.aspect_ratio, resolution=resolution)
        cost = estimate_video_cost(scene.duration_s, resolution, models.data)
        label = f"장면 {n} {scene.scene_id}"
        if reuse.already_here(target_dir, scene.scene_id, compiled.prompt_sha256):
            print(f"  {label}: 이 프로젝트에 같은 프롬프트의 영상이 이미 있다. 가져오지 않는다")
            continue
        found = reuse.find_reusable(source_outputs, compiled.prompt_sha256, model_id, request["response_format"])
        if found is None:
            print(f"  {label}: 같은 프롬프트로 만든 영상이 없다. 생성해야 한다 (추정 ${cost:.2f})")
            continue
        if args.dry_run:
            print(f"  {label}: 가져올 수 있다 — 실행 {found.run_id} (다시 만들면 추정 ${cost:.2f})")
        else:
            video = reuse.bring(found, target_dir, scene.scene_id, args.episode, source)
            print(f"  {label}: 가져왔다 — {video}")
        brought += 1
        saved += cost
    verb = "가져올 수 있는" if args.dry_run else "가져온"
    print(f"{verb} 영상 {brought}개 · 다시 만들지 않아 아끼는 추정 비용 ${saved:.2f}")
    if args.dry_run:
        print("[dry-run] 복사하지 않았다.")
    elif brought:
        print("가져온 영상의 실행 기록에는 어디서 왔는지가 적혀 있고 추정 비용은 0 이다. 이어서 조립하면 된다.")
    return 0


def _audio_dirs(episode: str) -> tuple[Path, Path]:
    return OUTPUT_DIR / "audio" / episode, OUTPUT_DIR / "episodes" / episode


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _audio_budget(cost: float, episode: str, budget, label: str) -> int:
    """실행 예산과 편 예산을 본다. 넘으면 3."""
    try:
        BudgetGuard(_run_budget_usd(budget.data)).charge(cost, label)
    except BudgetExceeded as exc:
        print(f"[막힘] {exc}")
        return 3
    spent = ledger.summarize(ledger.collect(OUTPUT_DIR, episode))
    cap = float(os.environ.get("ASS_EPISODE_BUDGET_USD", "").strip() or budget.data["episode_budget_usd"])
    used = spent.ok_usd + spent.failed_usd
    if used + cost > cap:
        print(f"[막힘] 이 편의 예산 상한을 넘는다. 지금까지 추정 ${used:.2f} + 이번 ${cost:.2f} > 상한 ${cap:.2f}")
        return 3
    return 0


def _mix(episode: str, scenes, policy, *, dry_run: bool = False) -> int:
    """조립한 한 편에 내레이션과 음악을 섞는다. 그림은 다시 만들지 않는다. 비용 없음."""
    recipe = load_policy("assemble_recipe")
    audio_dir, out_dir = _audio_dirs(episode)
    name = recipe.data["output_name"]
    video, manifest = out_dir / f"{name}.mp4", _read_json(out_dir / f"{name}.assembly.json")
    if not video.is_file() or not manifest.get("clips"):
        print(f"\n[섞기] 조립한 한 편이 없다 ({video.name}). 소리는 만들어 두었다. ass assemble --episode {episode} 뒤에 "
              f"ass voice --episode {episode} --mix-only 로 섞는다.")
        return 0
    offsets, at = {}, 0.0
    for clip in manifest["clips"]:
        offsets[clip["scene_id"]] = round(at, 2)
        at += float(clip["end_s"]) - float(clip["start_s"])       # 조립 기록에는 장면마다 쓴 구간의 시작과 끝이 남는다
    total = float((manifest.get("result") or {}).get("duration_s") or at)
    has_audio = bool((manifest.get("result") or {}).get("has_audio", True))
    made = _read_json(audio_dir / "narration.json").get("lines", {})
    model_id = load_policy("models").data["speech"]["id"]
    lines, stale = [], []
    for line in audio.narration_lines(scenes, policy.data, model_id):
        entry = made.get(line.id)
        if entry and entry.get("key") == line.key and Path(entry["path"]).is_file():
            line.path, line.duration_s = entry["path"], entry.get("duration_s")
            lines.append(line)
        elif entry:
            stale.append(line.id)
    audio.place(lines, offsets)
    music_doc = _read_json(audio_dir / "music.json")
    music = Path(music_doc["path"]) if music_doc.get("path") and Path(music_doc["path"]).is_file() else None
    if music is not None and not (audio_dir / f"music.{music_doc.get('run_id')}.api_run.json").is_file():
        print("[섞기] 음악 파일에 실행 기록이 없다. ass music 으로 만든 음악만 섞는다 (음악 출처 통제).")
        music = None
    out = out_dir / f"{policy.data['mix']['output_name']}.mp4"
    try:
        command = audio.mix_command(video, has_audio, lines, music, out, total, policy.data, recipe.data, assembler._tool("ffmpeg"))
    except audio.AudioError as exc:
        print(f"\n[섞기] {exc}")
        return 0
    mix = policy.data["mix"]
    print(f"\n섞기: {video.name} + 내레이션 {len(lines)}줄 + 음악 {'있음' if music else '없음'} "
          f"(장면 소리 {mix['scene_audio_db']}dB, 내레이션 {mix['narration_db']}dB, 음악 {mix['music_db']}dB)")
    if stale:
        print(f"[주의] 대본이나 목소리가 바뀌어 섞지 않은 줄: {', '.join(stale)}. ass voice 로 다시 만든다.")
    if dry_run:
        print("[dry-run] FFmpeg 를 실행하지 않았다.")
        return 0
    result = __import__("subprocess").run(command, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"[섞기] FFmpeg 가 실패했다: {result.stderr.strip().splitlines()[-1:]}")
        return 2
    info = assembler.probe(out)
    (out_dir / f"{mix['output_name']}.mix.json").write_text(json.dumps({
        "episode": episode, "video": str(video), "output": str(out), "total_s": total, "levels_db": mix,
        "narration": [l.model_dump() for l in lines], "music": music_doc if music else None,
        "policy_hashes": {policy.name: policy.policy_hash, recipe.name: recipe.policy_hash},
        "created_at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"저장: {out} ({info.duration_s:.2f}초, {info.size_bytes / 1e6:.1f}MB). 그림은 {video.name} 그대로다.")
    return 0


def cmd_voice(args: argparse.Namespace) -> int:
    """내레이션을 줄마다 만들어 조립한 한 편에 입힌다 (10장)."""
    policy, models, budget = load_policy("audio_policy"), load_policy("models"), load_policy("budget_policy")
    scenes = _load_episode(args.episode)
    if args.mix_only:
        return _mix(args.episode, scenes, policy, dry_run=args.dry_run)
    speech = models.data["speech"]
    voice, style = policy.data["voice"]["voice"], policy.data["voice"]["style_en"]
    lines = audio.narration_lines(scenes, policy.data, speech["id"])
    if args.scene:
        lines = [l for l in lines if l.scene_id == scenes[args.scene - 1].scene_id]
    if not lines:
        print("내레이션이 적힌 구간이 없다. 장면 사양의 narration_ko 를 본다.")
        return 2
    for line in lines:                                       # 내레이션도 제품 표현 가드를 지난다
        violations = ClaimsGuard().find(line.text, "narration")
        if violations:
            print(f"[막힘] {line.id}: 제품 표현 가드 위반 " + ", ".join(f"'{v.term}' [{v.category}]" for v in violations))
            return 4
    audio_dir, _ = _audio_dirs(args.episode)
    manifest_path = audio_dir / "narration.json"
    made = _read_json(manifest_path).get("lines", {})
    todo = []
    for line in lines:
        entry = made.get(line.id)
        if not args.force and entry and entry.get("key") == line.key and Path(entry["path"]).is_file():
            line.path, line.duration_s = entry["path"], entry.get("duration_s")
        else:
            todo.append(line)
    try:
        cost = estimate_speech_cost(sum(l.slot_s for l in todo), models.data,
                                    allow_secondary=budget.data.get("on_unknown_price") == "warn")
    except UnknownPrice as exc:
        print(f"[막힘] {exc}")
        return 2
    print(f"모델 {speech['id']} | 목소리 {voice} | 내레이션 {len(lines)}줄 가운데 새로 만들 것 {len(todo)}줄 | 추정 ${cost:.4f}")
    if todo and speech.get("price_usd_per_second") is None:
        print("  음성의 단가는 공식 가격표로 확인하지 못했다. 추정은 2차 자료의 값으로, 구간 길이만큼 말한다고 치고 셈했다.")
    print(f"  말투: {style}")
    for line in lines:
        print(f"  {line.id:<18}{line.start_s:>4g}~{line.end_s:<4g}초  {line.chars:>3}자  {'새로' if line in todo else '그대로'}  {line.text}")
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    request = audio.speech_request(todo[0].text, model=speech["id"], voice=voice, style=style) if todo else {}
    record = RunRecord(
        run_id=run_id, purpose=f"ass voice {args.episode}", episode=args.episode, model=speech["id"], request=request,
        policy_hashes={p.name: p.policy_hash for p in (policy, models, budget)}, estimated_cost_usd=cost, mode="speech",
        inputs=[{"line": l.id, "key": l.key, "chars": l.chars} for l in todo])
    record_path = audio_dir / f"voice.{run_id}.api_run.json"
    if args.dry_run:
        record.status = "dry_run"
        if todo:
            print("\n첫 줄의 요청:")
            print(json.dumps(request, ensure_ascii=False, indent=2))
        print(f"\n[dry-run] 호출하지 않았다. 기록: {record.save(record_path)}")
        return 0
    if todo:
        if not os.environ.get("GEMINI_API_KEY"):
            print("\nGEMINI_API_KEY 가 없다. .env.example 을 .env 로 복사해 키를 넣는다. ass doctor 로 확인한다.")
            return 2
        blocked = _audio_budget(cost, args.episode, budget, f"내레이션 {len(todo)}줄")
        if blocked:
            return blocked
        elapsed = 0.0
        for line in todo:
            out = audio_dir / "voice" / f"{line.id}.{line.key}.wav"
            try:
                record.attempts += 1
                result = audio.generate(audio.speech_request(line.text, model=speech["id"], voice=voice, style=style), out)
                line.path, line.duration_s = str(out), audio.duration_of(out)
            except Exception as exc:
                record.status, record.error, record.elapsed_s = "error", f"{line.id}: {type(exc).__name__}: {exc}", round(elapsed, 2)
                print(f"\n실패: {record.error}")
                hint = omni_client.explain_error(exc)
                if hint:
                    print(f"조치: {hint}")
                print(f"기록: {record.save(record_path)}")
                return 1
            elapsed += result.elapsed_s
            made[line.id] = {"key": line.key, "path": line.path, "duration_s": line.duration_s, "text": line.text, "run_id": run_id}
            audio_dir.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps({"voice": voice, "style": style, "model": speech["id"], "lines": made},
                                                ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        record.elapsed_s, record.output_path = round(elapsed, 2), str(audio_dir / "voice")
        print(f"\n만든 음성 {len(todo)}줄 ({elapsed:.1f}초 소요). 기록: {record.save(record_path)}")
    warn = float(policy.data["voice"]["overflow_warn_s"])
    print(f"\n{'줄':<18}{'구간':>6}{'음성':>8}{'넘침':>7}")
    for line in lines:
        if line.duration_s is not None:
            print(f"{line.id:<18}{line.slot_s:>5g}초{line.duration_s:>7.2f}초{line.over_s:>6.2f}초"
                  f"{'  ← 구간보다 길다. 대본을 줄인다' if line.over_s > warn else ''}")
    rate = audio.chars_per_second(lines)
    if rate:
        print(f"읽은 빠르기: 1초에 {rate}자 (공백 제외). production_spec.yaml 의 narration_max_chars_per_s 와 견준다.")
    return _mix(args.episode, scenes, policy)


def cmd_music(args: argparse.Namespace) -> int:
    """배경 음악을 한 곡 만들어 조립한 한 편에 입힌다 (10장)."""
    policy, models, budget = load_policy("audio_policy"), load_policy("models"), load_policy("budget_policy")
    scenes = _load_episode(args.episode)
    if args.mix_only:
        return _mix(args.episode, scenes, policy, dry_run=args.dry_run)
    kind = "clip" if args.clip else policy.data["music"]["kind"]
    model_id = models.data["music"]["clip_id" if kind == "clip" else "id"]
    audio_dir, out_dir = _audio_dirs(args.episode)
    assembled = _read_json(out_dir / f"{load_policy('assemble_recipe').data['output_name']}.assembly.json")
    total = float((assembled.get("result") or {}).get("duration_s") or sum(s.duration_s for s in scenes))
    prompt = audio.music_prompt(policy.data, total)
    try:
        cost = estimate_music_cost(kind, models.data)
    except UnknownPrice as exc:
        print(f"[막힘] {exc}")
        return 2
    request = audio.music_request(prompt, model=model_id)
    print(f"모델 {model_id} | 한 곡 | 편의 길이 {total:.2f}초 | 추정 ${cost:.2f}")
    if kind == "clip":
        print(f"  클립 모델은 늘 30초다. 편의 길이 {total:.0f}초보다 짧아 뒤쪽에는 음악이 없다. 분위기를 싸게 들어 보는 데 쓴다.")
    else:
        print("  곡의 길이는 프롬프트로 유도할 뿐 정할 수 없다. 섞을 때 편의 길이에서 자르고 끝을 줄여 나간다.")
    print(prompt)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    record = RunRecord(
        run_id=run_id, purpose=f"ass music {args.episode}", episode=args.episode, model=model_id, request=request,
        prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        policy_hashes={p.name: p.policy_hash for p in (policy, models, budget)}, estimated_cost_usd=cost, mode="music")
    record_path = audio_dir / f"music.{run_id}.api_run.json"
    if args.dry_run:
        record.status = "dry_run"
        print(f"\n[dry-run] 호출하지 않았다. 기록: {record.save(record_path)}")
        return 0
    if not os.environ.get("GEMINI_API_KEY"):
        print("\nGEMINI_API_KEY 가 없다. .env.example 을 .env 로 복사해 키를 넣는다. ass doctor 로 확인한다.")
        return 2
    blocked = _audio_budget(cost, args.episode, budget, "배경 음악 한 곡")
    if blocked:
        return blocked
    out = audio_dir / f"music.{run_id}.mp3"
    try:
        record.attempts = 1
        result = audio.generate(request, out)
        seconds = audio.duration_of(out)
    except Exception as exc:
        record.status, record.error = "error", f"{type(exc).__name__}: {exc}"
        print(f"\n실패: {record.error}")
        hint = omni_client.explain_error(exc)
        if hint:
            print(f"조치: {hint}")
        print(f"기록: {record.save(record_path)}")
        return 1
    record.interaction_id, record.output_path, record.elapsed_s = result.interaction_id, str(out), result.elapsed_s
    record.notes = f"returned_s={seconds}"
    print(f"\n저장: {out} ({seconds:.2f}초, {result.bytes_written / 1e6:.1f}MB, {result.elapsed_s}초 소요)")
    if seconds < total:
        print(f"[주의] 곡이 편보다 {total - seconds:.1f}초 짧다. 뒤쪽에는 음악이 없다.")
    if result.text:
        print("모델이 함께 돌려준 글(가사나 구성). 가사가 보이면 연주곡 지시가 지켜지지 않은 것이다. 들어 보고 다시 뽑는다:")
        for text_line in result.text.strip().splitlines()[:6]:
            print(f"  {text_line}")
    (audio_dir / "music.json").write_text(json.dumps(
        {"run_id": run_id, "path": str(out), "duration_s": seconds, "model": model_id, "kind": kind, "prompt": prompt},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"기록: {record.save(record_path)}")
    return _mix(args.episode, scenes, policy)


def _release_state(episode: str):
    """승인과 발행이 함께 보는 것: 올릴 파일, 점검, 경로."""
    spec, recipe = load_policy("production_spec"), load_policy("assemble_recipe")
    policy, audio_policy = load_policy("publish_policy"), load_policy("audio_policy")
    scenes = _load_episode(episode)
    out_dir, release_dir = OUTPUT_DIR / "episodes" / episode, OUTPUT_DIR / "release" / episode
    draft_name = recipe.data["output_name"]
    video, mixed = release.target(out_dir, draft_name, audio_policy.data["mix"]["output_name"])
    assembly = _read_json(out_dir / f"{draft_name}.assembly.json")
    duration = None
    if video.is_file():
        try:
            duration = assembler.probe(video).duration_s
        except assembler.AssembleError:
            pass
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    runs = {c["scene_id"]: c.get("run_id") for c in assembly.get("clips", [])}
    third_party = {}
    for scene in scenes:
        if any(not bible.get(pid).is_own for pid in scene.products):
            record = _read_json(OUTPUT_DIR / "renders" / episode / f"{scene.scene_id}.{runs.get(scene.scene_id)}.api_run.json")
            third_party[scene.scene_id] = record.get("approved_by")
    checks = release.run_checks(
        video=video, mixed=mixed, duration_s=duration, assembly=assembly, draft=out_dir / f"{draft_name}.mp4", spec=spec.data,
        verdicts=quality.latest(OUTPUT_DIR / "quality" / episode),
        verdict_names=load_policy("quality_policy").data["verdict"]["names_ko"], third_party=third_party, policy=policy.data)
    return scenes, video, checks, release_dir, policy, assembly


def _release_meta(scenes, policy, title: str | None):
    """올릴 제목과 설명. 소재 요약(편의 episode_id 와 이름이 같은 파일)에서 읽는다. 둘째 값은 막는 까닭."""
    brief_path = EXAMPLE_DIR / "source_briefs" / f"{scenes[0].episode_id}.yaml"
    brief = load_yaml(brief_path) if brief_path.is_file() else {}
    try:
        meta = release.metadata(title=title or brief.get("title_ko", ""), promise=brief.get("promise_ko", ""), policy=policy.data)
    except release.ReleaseError as exc:
        return None, str(exc)
    for field in ("title", "description"):
        violations = ClaimsGuard().find(meta[field], field)
        if violations:
            return None, f"{field}: 제품 표현 가드 위반 " + ", ".join(f"'{v.term}' [{v.category}]" for v in violations)
    meta["source"] = "--title" if title else (str(brief_path) if brief else "없음")
    return meta, None


def _print_checks(checks) -> None:
    for c in checks:
        mark = "ok  " if c.ok else ("막힘" if c.blocking else "확인")
        print(f"  [{mark}] {c.name}: {c.note}")


def cmd_approve(args: argparse.Namespace) -> int:
    """올릴 한 편을 점검해 보여 주고, 사람의 승인이나 돌려보냄을 기록한다 (11장). API를 호출하지 않는다."""
    scenes, video, checks, release_dir, policy, _ = _release_state(args.episode)
    path = release_dir / "approval.json"
    meta, why_not = _release_meta(scenes, policy, args.title)
    checks.append(release.Check(name="제목과 설명", ok=meta is not None, blocking=True,
                                note="아래에 적었다. 영상과 맞는지 읽어 본다" if meta else why_not))
    print(f"승인 대상: {video}")
    _print_checks(checks)
    if meta:                                         # 사람이 승인하는 것은 영상만이 아니다. 함께 올라가는 글도 본다
        print(f"  제목: {meta['title']}")
        print("  설명: " + " / ".join(t for t in meta["description"].splitlines() if t))
        print(f"  (제목과 설명의 출처: {meta['source']})")
    stopped = release.blocked(checks)
    current = release.load_approval(path)
    if current and not (args.by or args.reject):
        print(f"\n지금의 승인 기록: {release.approval_state(current, video)[1]}")
    if not (args.by or args.reject):
        print("\n기록하지 않았다. 한 편을 처음부터 끝까지 보고, 승인하려면 승인하는 사람의 이름을 적는다 (--by 이름). "
              "돌려보내려면 --reject --note 사유.")
        return 1 if stopped else 0
    if args.reject:
        doc = {"decision": "rejected", "by": (args.by or "").strip() or None, "note": args.note or "", "at": release.now(),
               "file": str(video)}
        verb = "돌려보냈다"
    else:
        if stopped:
            print("\n[막힘] 승인할 수 없다: " + ", ".join(c.name for c in stopped))
            return 2
        doc = {"decision": "approved", "approved_by": args.by.strip(), "note": args.note or "", "at": release.now(),
               "file": str(video), "sha256": release.sha256_file(video),
               "title": meta["title"], "description": meta["description"],
               "unresolved": [c.name for c in checks if not c.ok],
               "checks": [c.model_dump() for c in checks], "policy_hash": policy.policy_hash}
        verb = f"{args.by.strip()} 의 승인을 기록했다"
    release_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{verb}. 기록: {path}")
    if not args.reject:
        if doc["unresolved"]:
            print("  확인으로 남은 것을 알고 승인한 것으로 적었다: " + ", ".join(doc["unresolved"]))
        print("  이 승인은 지금 이 파일과 이 제목, 설명에만 유효하다. 하나라도 바뀌면 다시 승인한다.")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    """승인된 한 편을 YouTube 에 비공개로 올리고 발행 기록을 남긴다 (11장)."""
    scenes, video, checks, release_dir, policy, assembly = _release_state(args.episode)
    approval = release.load_approval(release_dir / "approval.json")
    meta, why_not = _release_meta(scenes, policy, args.title or (approval or {}).get("title"))
    if meta is None:
        print(f"[막힘] {why_not}")
        return 2
    try:
        body = release.youtube_body(meta, policy.data)
    except release.ReleaseError as exc:
        print(f"[막힘] {exc}")
        return 2
    ok, why = release.approval_state(approval, video, meta)
    print(f"올릴 파일: {video}")
    print(f"승인: {why}")
    print(f"제목: {meta['title']}")
    print("설명: " + " / ".join(t for t in meta["description"].splitlines() if t))
    status = body["status"]
    print(f"공개 범위 {status['privacyStatus']} · 아동용 아님 · AI 공시(containsSyntheticMedia) {str(status['containsSyntheticMedia']).lower()} · "
          f"태그 {', '.join(meta['tags'])}")
    manifest_path = release_dir / "release_manifest.json"
    spent = ledger.summarize(ledger.collect(OUTPUT_DIR, args.episode))
    manifest = {
        "episode": args.episode, "created_at": release.now(), "file": str(video),
        "sha256": release.sha256_file(video) if video.is_file() else None, "approval": approval, "youtube_request": body,
        "scenes": [{"scene_id": c["scene_id"], "run_id": c.get("run_id")} for c in assembly.get("clips", [])],
        "checks": [c.model_dump() for c in checks], "estimated_cost_usd": round(spent.ok_usd + spent.failed_usd, 4),
        "policy_hashes": {p.name: p.policy_hash for p in (policy, load_policy("production_spec"), load_policy("audio_policy"))},
        "youtube": None,
    }
    if args.dry_run:
        print("\n보낼 요청 (videos.insert, part=snippet,status):")
        print(json.dumps(body, ensure_ascii=False, indent=2))
        print("\n[dry-run] 올리지 않았다." + ("" if ok else f" 실제로 올리려면 먼저 승인한다: {why}"))
        return 0
    if policy.data["approval"]["required"] and not ok:
        print(f"\n[막힘] {why}. ass approve --episode {args.episode} --by 이름")
        return 2
    previous = _read_json(manifest_path)
    if (previous.get("youtube") or {}).get("id") and previous.get("sha256") == manifest["sha256"] and not args.again:
        print(f"\n[막힘] 이 파일은 이미 올렸다: {previous['youtube']['url']}. 한 번 더 올리려면 --again")
        return 2
    release_dir.mkdir(parents=True, exist_ok=True)
    secrets = Path(os.environ.get("YOUTUBE_CLIENT_SECRET", "") or ROOT / "client_secret.json")
    try:
        response = release.upload(video, body, secrets=secrets, token=ROOT / ".youtube_token.json",
                                  notify=bool(policy.data["youtube"]["notify_subscribers"]))
    except release.ReleaseError as exc:
        print(f"\n[막힘] {exc}")
        return 2
    except Exception as exc:
        manifest["error"] = f"{type(exc).__name__}: {exc}"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n실패: {manifest['error']}\n기록: {manifest_path}")
        return 1
    video_id = response.get("id")
    snippet = response.get("snippet") or {}
    manifest["youtube"] = {"id": video_id, "url": f"https://youtu.be/{video_id}", "uploaded_at": release.now(),
                           "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
                           "channel_id": snippet.get("channelId"), "channel_title": snippet.get("channelTitle"),
                           "status": response.get("status")}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n올렸다: {manifest['youtube']['url']} ({status['privacyStatus']})")
    print(f"채널: {snippet.get('channelTitle') or '응답에 없음'} ({snippet.get('channelId') or '?'}). 동의할 때 고른 계정의 채널이다.")
    print(f"비공개 영상은 이 채널의 주인으로 로그인해야 보인다: {manifest['youtube']['studio_url']}")
    print("공개로 바꾸는 것은 YouTube Studio 에서 사람이 한다. 이 프로그램은 공개로 올리지 않는다.")
    print(f"발행 기록: {manifest_path}")
    return 0


def cmd_assemble(args: argparse.Namespace) -> int:
    """장면 영상을 차례로 이어 붙여 초안 한 편을 만든다. API를 호출하지 않는다."""
    spec = load_policy("production_spec")
    recipe = load_policy("assemble_recipe")
    scenes = _load_episode(args.episode)
    picks = dict(p.split("=", 1) for p in args.pick or [])
    render_dir = OUTPUT_DIR / "renders" / args.episode
    out_dir = OUTPUT_DIR / "episodes" / args.episode
    name = args.name or recipe.data["output_name"]

    try:
        clips = []
        for n, scene in enumerate(scenes, 1):
            run_id = picks.get(str(n)) or picks.get(scene.scene_id)
            path, rid = assembler.find_render(render_dir, scene.scene_id, run_id,
                                              load_policy("production_spec").data["shot"].get("final_resolution"))
            clips.append((path, rid, assembler.probe(path)))
        assembly = assembler.plan(args.episode, scenes, clips, recipe.data, spec.data, out_dir / f"{name}.mp4")
    except assembler.AssembleError as exc:
        print(f"[조립] {exc}")
        return 2

    print(f"{'장면':<22}{'요청':>6}{'실제':>8}{'사용':>8}  {'크기':<10}{'프레임':>7}  소리  실행 기록")
    for c in assembly.clips:
        print(f"{c.scene_id:<22}{c.requested_s:>5g}초{c.info.duration_s:>7.2f}초{c.used_s:>7.2f}초  "
              f"{c.info.width}x{c.info.height:<6}{c.info.fps:>6g}  {'있음' if c.info.has_audio else '없음'}  "
              f"{c.run_id or '없음'}")
    for note in assembly.notes:
        print(f"[주의] {note}")
    for problem in assembly.problems:
        print(f"[형식·길이 정책] {problem}")
    print(f"전체 길이 {assembly.total_s:.2f}초")

    srt = assembler.srt_text(scenes, assembly)
    burn = name + ".srt" if recipe.data.get("captions", {}).get("burn") and srt.strip() else None
    if burn and not assembler.has_subtitles_filter():
        print("[막힘] 이 FFmpeg 에는 자막을 입히는 필터(subtitles)가 없다. libass 가 들어간 빌드로 바꾸거나 "
              "configs/assemble_recipe.yaml 의 captions.burn 을 false 로 둔다.")
        return 2
    if burn:
        c = recipe.data["captions"]
        print(f"자막을 그림에 입힌다: {srt.count(' --> ')}개, 글꼴 {c['font']} {c['font_size']}, 아래에서 {c['margin_v']}")
    if args.dry_run:
        assembly.command = assembler.build_command(assembly, recipe.data, subtitles=burn)
        print("\n[dry-run] FFmpeg 를 실행하지 않았다. 실행할 명령:")
        print(" ".join(f'"{part}"' if any(ch in part for ch in " ;[]") else part for part in assembly.command))
        return 1 if assembly.problems else 0
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{name}.srt").write_text(srt, encoding="utf-8")          # 입히려면 FFmpeg 보다 먼저 있어야 한다
        assembler.run(assembly, recipe.data, subtitles=burn)
        result = assembler.probe(out_dir / f"{name}.mp4")
    except assembler.AssembleError as exc:
        print(f"[조립] {exc}")
        return 2

    manifest = assembly.model_dump()
    manifest["captions_burned"] = bool(burn)
    manifest["result"] = result.model_dump()
    manifest["policy_hashes"] = {p.name: p.policy_hash for p in (spec, recipe)}
    manifest["created_at"] = datetime.now().isoformat(timespec="seconds")
    (out_dir / f"{name}.assembly.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n저장: {out_dir / (name + '.mp4')} ({result.duration_s:.2f}초, {result.width}x{result.height}, "
          f"{result.size_bytes / 1e6:.1f}MB)")
    print(f"자막: {out_dir / (name + '.srt')} " + ("(그림에 입혔다)" if burn else "(영상에 입히지 않았다. 재생기에서 자막 파일로 불러온다)"))
    print(f"기록: {out_dir / (name + '.assembly.json')}")
    review_path = out_dir / f"{name}.review.md"
    if review_path.is_file():           # 사람이 적은 것을 덮어쓰지 않는다
        print(f"검토 기록: {review_path} (이미 있다. 그대로 둔다)")
    else:
        review_path.write_text(assembler.review_template(assembly), encoding="utf-8")
        print(f"검토 기록: {review_path} (빈 양식. 초안을 보고 채운다)")
    print(f"policy_hash  production_spec={spec.policy_hash}  assemble_recipe={recipe.policy_hash}")
    return 1 if assembly.problems else 0


def cmd_cost(args: argparse.Namespace) -> int:
    """실행 기록을 모아 비용 장부(cost_ledger.csv)와 오류 기록(error_log.md)을 만든다."""
    rows = ledger.collect(OUTPUT_DIR, args.episode)
    out_dir = OUTPUT_DIR / "ledger"
    if not rows:
        print("실행 기록이 없다. ass render 를 먼저 실행한다.")
        return 0
    print(f"{'실행':<17}{'편':<15}{'장면':<20}{'길이':>5} {'해상도':<6}{'상태':<8}{'시도':>3}{'소요':>8}{'추정':>8}")
    for r in rows:
        length = f"{r.duration_s:g}초" if r.duration_s else "-"
        elapsed = f"{r.elapsed_s:.0f}초" if r.elapsed_s else "-"
        print(f"{r.run_id:<17}{r.episode:<15}{(r.scene_id or '-'):<20}{length:>5} {r.resolution:<6}"
              f"{('reused' if r.reused_from else r.status):<8}{r.calls:>3}{elapsed:>8}{'$' + format(r.charged_estimate_usd, '.2f'):>8}")
    s = ledger.summarize(rows)
    scope = args.episode or "전체"
    print(f"\n[{scope}] 성공 {s.ok_calls}건 추정 ${s.ok_usd:.2f} (영상 {s.ok_seconds:g}초, 처리 시간 {s.elapsed_s:.0f}초)")
    print(f"[{scope}] 실패한 시도 {s.failed_calls}건 추정 ${s.failed_usd:.2f} — 청구 여부는 확인하지 못했다. 결제 화면에서 본다")
    print(f"[{scope}] 요청만 확인 {s.dry_runs}건 $0.00")
    if s.reused:
        print(f"[{scope}] 가져온 영상 {s.reused}건 $0.00 (다시 만들지 않아 아낀 추정 ${s.reused_saved_usd:.2f})")
    print(f"[{scope}] 추정 합계 ${s.ok_usd:.2f} ~ ${s.worst_case_usd:.2f} (실패한 시도가 모두 청구될 때)")
    if s.ok_seconds:
        print(f"[{scope}] 영상 1초를 만드는 데 걸린 시간 {s.elapsed_s / s.ok_seconds:.1f}초")
    everything = ledger.collect(OUTPUT_DIR)      # 화면에는 고른 편만, 파일에는 늘 전체를 쓴다
    print(f"\n장부: {ledger.write_csv(everything, out_dir / 'cost_ledger.csv')} (전체 {len(everything)}건)")
    error_path = out_dir / "error_log.md"
    error_path.write_text(ledger.error_log_markdown(everything), encoding="utf-8")
    print(f"오류 기록: {error_path}")
    if args.billed is not None:
        row = ledger.append_billing_check(out_dir / "billing_checks.csv", scope, s.ok_usd, args.billed, args.note or "")
        print(f"실제 청구액 ${row['billed_usd']:.2f} · 성공 호출 추정 ${row['estimated_usd']:.2f} · "
              f"차이 {row['diff_usd']:+.2f} → {out_dir / 'billing_checks.csv'}")
    else:
        print("실제 청구액은 AI Studio 의 Billing 화면에서 보고 적는다. 콘솔: [작업] → 실제 청구액 적기 · 명령: ass cost --billed 금액")
    return 0


def _print_findings(findings: list, product_id: str | None = None) -> None:
    for f in findings:
        if product_id is None or f.product_id == product_id:
            mark = "[막힘]" if f.level == "error" else "[주의]"
            print(f"  {mark} {f.where}: {f.message}")


def cmd_bible(args: argparse.Namespace) -> int:
    """제품 바이블을 점검한다. 외형 서술, 사실의 출처, 표현, 레퍼런스 상태를 본다. 비용 없음."""
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    rules = load_policy("bible_rules")
    recipe = load_policy("reference_sheet").data
    findings = bible_lint.lint_bible(bible, rules.data, ClaimsGuard())
    products = [bible.get(args.product)] if args.product else list(bible.products.values())
    print(f"제품 바이블 v{bible.version} · 제품 {len(bible.products)}개 · {EXAMPLE_DIR / 'product_bible.yaml'}")
    for product in products:
        own = "자사" if product.is_own else "타사 (이 제품이 나오는 장면은 사람 승인)"
        print(f"\n{product.id} — {product.name_ko} · {own}")
        print(f"  외형: {product.appearance_en}")
        print(f"  사실 {len(product.facts)}개 · 써도 되는 표현 {len(product.say)}개 · 쓰지 않는 표현 {len(product.dont_say)}개")
        manifest = reference_sheet.load_manifest(reference_sheet.manifest_path(product.id, recipe, EXAMPLE_DIR))
        print(f"  레퍼런스: {reference_sheet.manifest_line(manifest)}")
        for problem in reference_sheet.manifest_problems(product, manifest, recipe, EXAMPLE_DIR):
            print(f"  [주의] 레퍼런스: {problem}")
        _print_findings(findings, product.id)
    shown = [f for f in findings if not args.product or f.product_id == args.product]
    errors = sum(f.level == "error" for f in shown)
    print(f"\n막힘 {errors}건 · 주의 {len(shown) - errors}건 · 규칙 bible_rules={rules.policy_hash}")
    print("이 점검은 형식을 본다. 사실이 참인지, 표현이 법에 맞는지는 사람이 확인한다.")
    return 4 if errors else 0


def cmd_consistency(args: argparse.Namespace) -> int:
    """장면마다 정지 화면을 뽑아 레퍼런스 옆에 붙이고, 사람이 적을 점검표와 실행 표를 만든다. 호출하지 않는다."""
    policy = load_policy("generation_modes").data
    recipe = load_policy("reference_sheet").data
    render_dir = OUTPUT_DIR / "renders" / args.episode
    rows = consistency.collect(render_dir, latest_only=not args.all)
    if not rows:
        print(f"[막힘] 성공한 장면 생성이 없다: {render_dir}. 먼저 단계 “4. 장면 생성”을 실행한다.")
        return 2
    out_dir = OUTPUT_DIR / "consistency" / args.episode
    scenes = {s.scene_id: s for s in _load_episode(args.episode)}
    references: dict[str, str] = {}
    for row in rows:
        stills = consistency.extract_stills(row, out_dir / "stills", policy["consistency"]["still_fractions"])
        row.stills = [str(p) for p in stills]
        fronts = []
        for pid in (scenes[row.scene_id].products if row.scene_id in scenes else []):
            front = reference_sheet.reference_dir(pid, recipe, EXAMPLE_DIR) / f"{recipe['anchor_view']}{reference_sheet._extension(recipe)}"
            if front.is_file():
                fronts.append(front)
                references[pid] = str(front)
        if stills:
            sheet = reference_sheet.contact_sheet(fronts + stills, out_dir / f"{row.scene_id}.{row.mode}.{row.run_id}.sheet.jpg", 360)
            row.sheet = str(sheet) if sheet else None
        print(f"{row.scene_id} · {row.mode} · {row.run_id} · 정지 화면 {len(stills)}장"
              + (f" · 레퍼런스 {len(fronts)}장과 나란히 → {Path(row.sheet).name}" if row.sheet else ""))
    csv_path = consistency.write_csv(rows, out_dir / "mode_experiment.csv", policy["consistency"]["checklist"])
    report = out_dir / "consistency_report.md"
    if report.is_file():                      # 사람이 적은 점검표를 덮어쓰지 않는다
        report = out_dir / f"consistency_report.{datetime.now():%Y%m%d-%H%M%S}.md"
    report.write_text(consistency.report_markdown(args.episode, rows, policy, references,
                                                  datetime.now().isoformat(timespec="seconds")), encoding="utf-8")
    if not shutil.which("ffmpeg"):
        print("FFmpeg 가 없어 정지 화면을 뽑지 못했다. 표와 점검표만 만들었다. ass doctor 로 확인한다.")
    print(f"실행 표: {csv_path}\n점검표: {report}\n프로그램은 판정하지 않는다. 이음판을 열어 보고 점검표를 사람이 적는다.")
    return 0


def _dump_yaml(doc: dict, path, header: str) -> None:
    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(header + "\n" + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")


def _draft_call(kind: str, episode: str, prompt: str, system: str, policy, models, *, dry_run: bool):
    """글 모델을 한 번 부른다. (읽은 JSON 또는 None, 기록, 종료코드)를 돌려준다. 실패와 요청만 확인도 기록으로 남긴다."""
    text_model = models.data["text"]
    request = text_client.build_request(prompt, model=text_model.get("id"), system_instruction=system,
                                        temperature=policy.data.get("temperature"))
    budget = load_policy("budget_policy")
    cost = estimate_text_cost(len(prompt) + len(system), models.data, int(policy.data["output_tokens_ceiling"]))
    guard = BudgetGuard(_run_budget_usd(budget.data))
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = OUTPUT_DIR / "drafts" / episode
    record = RunRecord(
        run_id=run_id, purpose=f"ass {kind} {episode}", episode=episode, scene_id=kind, model=request["model"],
        request={"model": request["model"], "input_chars": len(prompt), "system_chars": len(system),
                 "generation_config": request.get("generation_config", {})},
        prompt_sha256=hashlib.sha256((system + "\n" + prompt).encode("utf-8")).hexdigest(),
        policy_hashes={p.name: p.policy_hash for p in (policy, models, budget)}, estimated_cost_usd=cost,
        notes="추정 비용은 어림 상한이다. 글자 수를 토큰 수로 쳤고 단가는 확인하지 못한 값이다",
    )
    record_path = out_dir / f"{kind}.{run_id}.api_run.json"
    print(f"모델 {request['model']} | 보내는 글 {len(prompt) + len(system)}자 | 어림 상한 ${cost:.4f} "
          f"(실행 예산 ${guard.cap_usd:.2f})")
    print("--- 지시 ---")
    print(system.strip())
    print("--- 보내는 글 ---")
    print(prompt)
    if dry_run:
        record.status = "dry_run"
        print(f"\n[dry-run] 호출하지 않았다. 기록: {record.save(record_path)}")
        return None, record, 0
    if not os.environ.get("GEMINI_API_KEY"):
        print("\nGEMINI_API_KEY 가 없다. .env.example 을 .env 로 복사해 키를 넣는다. ass doctor 로 확인한다.")
        return None, record, 2

    def before_attempt(attempt: int) -> None:
        guard.charge(cost, f"{kind} {episode} ({attempt}번째 시도)")
        record.attempts = attempt

    def on_retry(attempt: int, exc: BaseException, wait: float) -> None:
        print(f"\n{attempt}번째 시도 실패: {type(exc).__name__}: {exc}\n{wait:.0f}초 뒤에 다시 시도한다", flush=True)

    print("\n초안을 만드는 중 …", flush=True)
    try:
        result, record.attempt_errors = retry.call_with_retry(
            lambda: text_client.generate(request), load_policy("retry_policy").data,
            before_attempt=before_attempt, on_retry=on_retry)
    except Exception as exc:
        record.status, record.error = "error", f"{type(exc).__name__}: {exc}"
        record.attempt_errors = list(getattr(exc, "attempt_errors", []))
        record.save(record_path)
        print(f"실패: {record.error}")
        hint = omni_client.explain_error(exc)
        if hint:
            print(f"조치: {hint}")
        return None, record, 1
    record.interaction_id, record.elapsed_s = result.interaction_id, result.elapsed_s
    if result.usage:
        record.notes = f"{record.notes} | usage={json.dumps(result.usage, ensure_ascii=False, default=str)}"
    raw_path = out_dir / f"{kind}.{run_id}.answer.txt"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(result.text, encoding="utf-8")
    record.output_path = str(raw_path)
    try:
        doc = text_client.parse_json(result.text)
    except text_client.DraftParseError as exc:
        record.status, record.error = "error", f"DraftParseError: {exc}"
        record.save(record_path)
        print(f"실패: 모델의 답을 읽지 못했다. {exc}\n받은 글: {raw_path}")
        return None, record, 1
    record.save(record_path)
    print(f"받았다 ({result.elapsed_s:.1f}초). 받은 글: {raw_path}")
    tokens = text_client.token_counts(result.usage)
    if tokens:
        again = estimate_token_cost(tokens, models.data)
        print(f"쓴 토큰: 입력 {tokens['input']} · 출력 {tokens['output']} · 사고 {tokens['thought']} "
              f"| 토큰으로 다시 어림 ${again:.4f} (사고 토큰도 출력 값으로 쳤다. 단가는 확인하지 못한 값이다)")
    return doc, record, 0


def _print_check(issues: list[str]) -> None:
    if not issues:
        print("확인할 것: 프로그램이 찾은 것은 없다. 그래도 사람이 원문과 견주어 읽는다.")
        return
    print(f"확인할 것 {len(issues)}개:")
    for issue in issues:
        print(f"  ! {issue}")


def cmd_brief(args: argparse.Namespace) -> int:
    """원문(아이디어 한 줄, 본인 블로그 글, 본인 영상의 대본)에서 소재 요약의 초안을 만든다. 저장본은 건드리지 않는다."""
    if not args.owner_confirmed:
        print("[막힘] 내가 쓴 것이거나 쓸 권리가 있는 소재만 보낸다. 확인했으면 --owner-confirmed 를 붙인다. "
              "콘솔에서는 소재 입력의 “내가 쓴 것이거나 쓸 권리가 있는 소재다”에 표시한다.")
        return 2
    spec, policy, models = load_policy("production_spec"), load_policy("draft_policy"), load_policy("models")
    if args.format not in spec.data["formats"]:
        print(f"[막힘] 없는 형식: {args.format}. 있는 것: {', '.join(spec.data['formats'])}")
        return 2
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    product_ids = [p.strip() for p in (args.products or "").split(",") if p.strip()]
    try:
        products = [bible.get(pid) for pid in product_ids]
    except KeyError as exc:
        print(f"[막힘] {exc.args[0]}. 있는 제품: {', '.join(bible.products)}")
        return 2
    source_path = EXAMPLE_DIR / "sources" / f"{args.episode}.txt"
    source_text = args.idea or (source_path.read_text(encoding="utf-8") if source_path.is_file() else "")
    if args.source_type != "idea" and not args.origin:
        print("[막힘] 블로그 글이나 영상의 대본은 출처(--origin)를 적는다.")
        return 2
    try:
        prompt = drafting.brief_prompt(policy.data, source_type=args.source_type, fmt=args.format,
                                       format_spec=spec.data["formats"][args.format], products=products,
                                       source_text=source_text)
    except ValueError as exc:
        print(f"[막힘] {exc}. 원문은 소재 입력의 원문 칸에 적거나 {source_path} 에 둔다.")
        return 2
    draft, record, code = _draft_call("brief", args.episode, prompt, policy.data["brief"]["system"], policy, models,
                                      dry_run=args.dry_run)
    if draft is None:
        return code
    issues = drafting.check_brief(draft, source_text=source_text, source_type=args.source_type, products=products,
                                  quote_min_chars=int(policy.data["quote_min_chars"]))
    doc = drafting.brief_draft_doc(draft, episode=args.episode, source_type=args.source_type, fmt=args.format,
                                   origin=args.origin, product_ids=product_ids, issues=issues,
                                   model=record.model, created_at=record.created_at)
    target = EXAMPLE_DIR / "drafts" / args.episode / "brief.yaml"
    _dump_yaml(doc, target, f"# 소재 요약 초안 — {record.model} 이 만들었다. 사람이 고쳐서 저장해야 쓰인다")
    print(f"\n제목: {doc['title_ko']}\n약속: {doc['promise_ko']}")
    for n, point in enumerate(doc["key_points"], 1):
        print(f"요점 {n}: {point['text_ko']}")
        print(f"    인용: {point.get('quote', '—')} · 근거: {', '.join(point.get('evidence', [])) or '—'}")
    _print_check(issues)
    print(drafting.UNCHECKED_NOTE)
    print(f"초안: {target}\n다음: [입력] → ② 소재 입력 → [초안 불러오기]. 고친 뒤 저장한다.")
    return 0


def cmd_script(args: argparse.Namespace) -> int:
    """저장된 소재 요약에서 장면 사양 셋의 초안을 만든다. 저장본은 건드리지 않는다."""
    from ass.production.source_brief import load_source_brief

    spec, policy, models = load_policy("production_spec"), load_policy("draft_policy"), load_policy("models")
    brief_path = EXAMPLE_DIR / "source_briefs" / f"{args.episode}.yaml"
    if not brief_path.is_file():        # 견본은 편 폴더와 소재 요약의 이름이 다르다. 장면에 적힌 episode_id 로 찾는다
        scenes = sorted((EXAMPLE_DIR / "episodes" / args.episode).glob("scene_*.yaml"))
        if scenes:
            brief_path = EXAMPLE_DIR / "source_briefs" / f"{load_scene(scenes[0]).episode_id}.yaml"
    if not brief_path.is_file():
        print(f"[막힘] 소재 요약이 없다: {brief_path}. 먼저 소재 입력을 저장한다.")
        return 2
    try:
        brief = load_source_brief(brief_path)
    except Exception as exc:
        print(f"[막힘] 소재 요약을 읽지 못했다: {exc}")
        return 2
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    try:
        products = [bible.get(pid) for pid in brief.products]
    except KeyError as exc:
        print(f"[막힘] {exc.args[0]}")
        return 2
    format_spec = spec.data["formats"][brief.format]
    prompt = drafting.script_prompt(policy.data, brief=brief.model_dump(), format_spec=format_spec,
                                    production_spec=spec.data, products=products)
    draft, record, code = _draft_call("script", args.episode, prompt, policy.data["script"]["system"], policy, models,
                                      dry_run=args.dry_run)
    if draft is None:
        return code
    try:
        docs = drafting.scene_docs(draft, episode=args.episode, fmt=brief.format, format_spec=format_spec,
                                   product_ids=list(brief.products))
    except ValueError as exc:
        print(f"실패: {exc}")
        return 1
    issues = drafting.check_scenes(docs, products=products, production_spec=spec.data)
    folder = EXAMPLE_DIR / "drafts" / args.episode
    for n, doc in enumerate(docs, 1):
        _dump_yaml(doc, folder / f"scene_{n:02d}.yaml", f"# 장면 {n} 초안 — {record.model} 이 만들었다. 사람이 고쳐서 저장해야 쓰인다")
        print(f"\n=== 장면 {n} · {doc['role']} ===")
        for beat in doc["beats"]:
            print(f"[{beat.get('start_s')}-{beat.get('end_s')}s] {beat.get('visual_ko', '')}")
            print(f"    내레이션: {beat.get('narration_ko', '—')} · 자막: {beat.get('caption_ko', '—')} · "
                  f"근거: {', '.join(beat.get('evidence', [])) or '—'}")
    _dump_yaml({"by": record.model, "created_at": record.created_at, "check": issues}, folder / "script_check.yaml",
               "# 장면 초안에서 사람이 확인할 것")
    print()
    _print_check(issues)
    print(f"초안: {folder}\\scene_01.yaml … scene_{len(docs):02d}.yaml\n"
          f"다음: [입력] → ③ 장면 작성 → [초안 불러오기]. 장면마다 고친 뒤 저장한다.")
    return 0


def cmd_sheet(args: argparse.Namespace) -> int:
    """제품 레퍼런스 시트. 후보를 만들거나(--select 없이), 사람이 고른 후보를 기록한다(--select)."""
    bible = load_product_bible(EXAMPLE_DIR / "product_bible.yaml")
    try:
        product = bible.get(args.product)
    except KeyError as exc:
        print(f"[막힘] {exc.args[0]}. 있는 제품: {', '.join(bible.products)}")
        return 2
    recipe_policy = load_policy("reference_sheet")
    recipe = recipe_policy.data
    root = reference_sheet.sheet_root(product.id, OUTPUT_DIR)

    if args.select:                                   # ---- 고르기: 사람이 한다. 비용 없음
        try:
            picks, explicit = reference_sheet.parse_picks(args.select, recipe)
            manifest = reference_sheet.select(product, picks, recipe, EXAMPLE_DIR, OUTPUT_DIR, bible.version,
                                              args.by or "", args.note or "", explicit=explicit)
        except reference_sheet.SheetError as exc:
            print(f"[막힘] {exc}")
            return 4
        print(f"{product.id} 레퍼런스 {len(manifest['images'])}장 · 기록 {manifest['manifest_version']}판 · "
              f"{manifest['selected_by']} · {manifest['selected_at']}")
        for image in manifest["images"]:
            print(f"  {image['view']:<14}{image['from_version']}  {image['file']}  sha256 {image['sha256'][:12]}")
        print(f"기록: {reference_sheet.manifest_path(product.id, recipe, EXAMPLE_DIR)}")
        return 0

    findings = bible_lint.lint_bible(bible, load_policy("bible_rules").data, ClaimsGuard())
    if bible_lint.has_errors(findings, product.id):   # ---- 만들기 전에 바이블부터
        print(f"[막힘] {product.id}: 제품 바이블에 고칠 것이 있다. 틀린 서술로 만든 레퍼런스는 모든 장면에 퍼진다.")
        _print_findings([f for f in findings if f.level == "error"], product.id)
        return 4
    if not product.is_own and not args.approved_by:
        print(f"[막힘] {product.id} 는 타사 제품이다. 타사 제품의 이미지를 만드는 일은 사람이 승인한다 (--approved-by 이름).")
        print("  실제 타사 제품이라면 외형을 글로 지어내지 않는다. 직접 구입해 찍은 사진만 쓴다.")
        return 4

    models = load_policy("models")
    budget = load_policy("budget_policy")
    image_cfg = models.data["image"]
    photos = reference_sheet.photo_paths(product.id, recipe, EXAMPLE_DIR)
    mode = "photo" if photos else "text"
    version = reference_sheet.next_version(root)
    version_dir = root / version
    only = [v.strip() for v in args.views.split(",") if v.strip()] if args.views else None
    try:
        plans = reference_sheet.plan_views(product, recipe, photos, version_dir, only)
    except reference_sheet.SheetError as exc:
        print(f"[막힘] {exc}")
        return 4
    size = recipe["image"]["size"]
    unit = estimate_image_cost(size, models.data)
    total = round(unit * len(plans), 4)
    guard = BudgetGuard(_run_budget_usd(budget.data))

    print(f"{product.id} — {product.name_ko} · 후보 {version} · 방향 {len(plans)}개")
    if photos:
        print(f"만드는 길: 본인 사진 {len(photos)}장을 보고 그린다 ({reference_sheet.photo_dir(product.id, recipe, EXAMPLE_DIR)})")
    else:
        print(f"만드는 길: 사진이 없다. 외형 서술로 기준 방향({recipe['anchor_view']})을 먼저 만들고 나머지는 그것을 보고 그린다")
        print(f"  사진을 넣는 곳: {reference_sheet.photo_dir(product.id, recipe, EXAMPLE_DIR)}")
    print(f"모델 {image_cfg['id']} | {size} | {recipe['image']['aspect_ratio']} | "
          f"한 장 추정 ${unit:.4f} × {len(plans)} = ${total:.2f} (실행 예산 ${guard.cap_usd:.2f})")
    print("  추정에는 출력 이미지 값만 들어 있다. 입력과 사고 토큰은 따로 청구된다.")
    for plan in plans:
        refs = "기준 방향을 보고" if plan.uses_anchor else (f"사진 {len(plan.image_paths)}장을 보고" if plan.image_paths else "글만으로")
        print(f"\n[{plan.view_id} · {plan.name_ko}] {refs}")
        print(f"  {plan.prompt}")
    if total > guard.cap_usd:
        guard.charge(total, f"{product.id} 레퍼런스 시트 {len(plans)}장")

    if args.dry_run:
        print("\n[dry-run] 호출하지 않았다. 파일도 쓰지 않았다.")
        return 0
    if not os.environ.get("GEMINI_API_KEY"):
        print("\nGEMINI_API_KEY 가 없다. .env 에 키를 넣은 뒤 다시 실행한다.")
        return 2

    retry_policy = load_policy("retry_policy").data
    api_version = image_cfg.get("api_version", omni_client.DEFAULT_API_VERSION)
    made: list[str] = []
    failed = False
    for plan in plans:
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = version_dir / os.path.basename(plan.output_path)
        request = image_client.build_request(
            plan.prompt, model=image_cfg["id"], image_paths=plan.image_paths,
            aspect_ratio=recipe["image"]["aspect_ratio"], image_size=size, mime_type=recipe["image"]["mime_type"],
            max_images=int(image_cfg["max_reference_images"]))
        record = RunRecord(
            run_id=run_id, purpose=f"ass sheet {product.id} {plan.view_id}", episode="sheet",
            scene_id=f"{product.id}/{plan.view_id}", model=image_cfg["id"],
            request=image_client.summarize_request(request, plan.image_paths),
            prompt_sha256=hashlib.sha256(plan.prompt.encode("utf-8")).hexdigest(),
            policy_hashes={p.name: p.policy_hash for p in (models, recipe_policy, budget)},
            estimated_cost_usd=unit, notes=f"api_version={api_version} mode={mode} version={version}")

        def before_attempt(attempt: int, plan=plan, record=record) -> None:
            guard.charge(unit, f"{product.id} {plan.view_id} ({attempt}번째 시도)")
            record.attempts = attempt

        def on_retry(attempt: int, exc: BaseException, wait: float) -> None:
            print(f"{attempt}번째 시도 실패: {type(exc).__name__}: {exc}")
            print(f"{wait:.0f}초 뒤에 다시 시도한다 (남은 실행 예산 ${guard.remaining_usd:.2f})", flush=True)

        print(f"\n{plan.view_id} 생성 중 …", flush=True)
        try:
            result, record.attempt_errors = retry.call_with_retry(
                lambda request=request, out=out: image_client.generate(request, out, api_version=api_version),
                retry_policy, before_attempt=before_attempt, on_retry=on_retry)
        except Exception as exc:
            record.status = "error"
            record.error = f"{type(exc).__name__}: {exc}"
            record.attempt_errors = list(getattr(exc, "attempt_errors", []))
            hint = omni_client.explain_error(exc)
            if hint:
                record.notes = f"{record.notes} | {hint}"
            record.save(out.with_suffix(".api_run.json"))
            print(f"실패: {record.error}")
            if hint:
                print(f"조치: {hint}")
            failed = True
            break                                      # 기준 방향이 없으면 나머지를 만들 수 없다
        record.interaction_id = result.interaction_id
        record.output_path = result.image_path
        record.elapsed_s = result.elapsed_s
        if result.usage:
            record.notes = f"{record.notes} | usage={json.dumps(result.usage, ensure_ascii=False)}"
        record.save(out.with_suffix(".api_run.json"))
        made.append(plan.view_id)
        print(f"저장: {out} ({result.bytes_written / 1e6:.2f}MB, {result.elapsed_s:.0f}초)")

    if made:
        ext = os.path.splitext(plans[0].output_path)[1]
        order = [v["id"] for v in recipe["views"] if (version_dir / f"{v['id']}{ext}").is_file()]
        sheet = reference_sheet.contact_sheet([version_dir / f"{v}{ext}" for v in order],
                                              version_dir / "contact_sheet.png", int(recipe["contact_sheet"]["cell_px"]))
        (version_dir / "sheet.json").write_text(json.dumps({
            "product_id": product.id, "version": version, "mode": mode, "views": made,
            "photos": [{"file": p.name, "sha256": reference_sheet.sha256_file(p)} for p in photos],
            "appearance_en": product.appearance_en, "bible_version": bible.version,
            "approved_by": args.approved_by, "created_at": datetime.now().isoformat(timespec="seconds"),
            "estimated_cost_usd": round(guard.spent_usd, 4),
            "policy_hashes": {p.name: p.policy_hash for p in (models, recipe_policy)},
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n후보 {version}: {', '.join(made)} · 추정 ${guard.spent_usd:.2f}")
        if sheet:
            print(f"한눈에 보기: {sheet} (왼쪽부터 {', '.join(order)})")
        else:
            print("한눈에 보는 이음판은 만들지 못했다 (FFmpeg 가 없다). 낱장을 하나씩 연다.")
        print(f"보고 고른다: ass sheet --product {product.id} --select {version} --by 이름")
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ass", description="ASS (Automated Shorts Studio)",
        epilog="다른 명령은 해당 장에서 추가한다. 목록과 상태는 README 를 본다.",
    )
    parser.add_argument("--version", action="version", version=f"ass {__version__}")
    parser.add_argument("--project", default=None, metavar="이름",
                        help="이번 한 번만 이 프로젝트에서 실행한다. 견본은 sample. 기본은 현재 프로젝트")
    sub = parser.add_subparsers(dest="command", required=True)

    i = sub.add_parser("init", help="내 프로젝트 폴더를 만든다")
    i.add_argument("name", help="프로젝트 이름. 영문 소문자, 숫자, 밑줄")
    i.set_defaults(func=cmd_init)

    pj = sub.add_parser("project", help="현재 프로젝트를 보여 주거나 바꾼다")
    pj.add_argument("name", nargs="?", default=None, help="바꿀 프로젝트 이름. 견본은 sample")
    pj.set_defaults(func=cmd_project)

    d = sub.add_parser("doctor", help="환경 점검")
    d.add_argument("--write", action="store_true", help="docs/setup.md 로 저장")
    d.set_defaults(func=cmd_doctor)

    g = sub.add_parser("console", help="콘솔(화면)을 연다")
    g.set_defaults(func=cmd_console)

    m = sub.add_parser("map", help="여섯 단계 공정 지도와 명령의 상태")
    m.add_argument("--write", action="store_true", help="docs/workflow_map.md 로 저장")
    m.set_defaults(func=cmd_map)

    s = sub.add_parser("stack", help="기술 스택과 확인 상태")
    s.set_defaults(func=cmd_stack)

    c = sub.add_parser("compile", help="장면 사양 → 프롬프트·내레이션 대본 (비용 없음)")
    c.add_argument("--episode", default="product_intro", help="예제 폴더의 episodes 아래 이름")
    c.set_defaults(func=cmd_compile)

    r = sub.add_parser("render", help="장면 하나를 생성하고 실행 기록을 남김")
    r.add_argument("--episode", default="product_intro")
    r.add_argument("--scene", type=int, default=1, help="장면 번호 (1부터)")
    r.add_argument("--duration", type=int, default=None, help="초(3~15). 기본은 장면 사양의 길이")
    r.add_argument("--prompt", default=None, help="장면 사양 대신 쓸 프롬프트 한 줄 (--duration 필요)")
    r.add_argument("--resolution", default=None, choices=["360p", "720p", "1080p", "4k"],
                   help="기본은 production_spec 의 초안 해상도")
    r.add_argument("--aspect", default=None, choices=["9:16", "16:9"], help="화면비. 기본 9:16")
    r.add_argument("--delivery", default="inline", choices=["inline", "uri"],
                   help="결과를 받는 방식. 4MB 를 넘으면 uri")
    r.add_argument("--name", default=None, help="결과 파일 이름(확장자 없이). 기본은 장면 id 와 실행 시각")
    r.add_argument("--mode", default=None, choices=["text", "reference", "image", "frames"],
                   help="생성 모드. 기본은 글만(text). reference 는 5장에서 고른 제품 레퍼런스를 함께 보낸다")
    r.add_argument("--views", default=None, help="reference 모드에서 제품마다 보낼 방향. 쉼표로 여럿 (기본은 generation_modes.yaml)")
    r.add_argument("--first-frame", default=None, help="image, frames 모드의 첫 프레임 이미지")
    r.add_argument("--last-frame", default=None, help="frames 모드의 끝 프레임 이미지")
    r.add_argument("--first-frame-from", default=None, metavar="N[=RUN]",
                   help="앞 장면 N 의 마지막 프레임을 첫 프레임으로 쓴다 (첫 프레임 모드). 기본은 그 장면의 가장 최근 영상")
    r.add_argument("--extend", nargs="?", const="latest", default=None, metavar="RUN",
                   help="이 장면의 생성한 영상 뒤를 이어 붙인다. --duration 3~10 (기본 10). 결과는 renders/<편>/extend/")
    r.add_argument("--extend-prompt", default=None, help="연장 요청에 덧붙일 영어 한 줄 (무엇이 이어지는가)")
    r.add_argument("--approved-by", default=None, help="타사 제품이 나오는 장면을 승인하는 사람의 이름")
    r.add_argument("--final", action="store_true",
                   help="본 생성. 채점에서 통과한 초안이 있는 장면을 본 생성 해상도(production_spec 의 final_resolution)로 다시 뽑는다")
    r.add_argument("--variant", default=None, help="시안 변주의 이름. 빛과 분위기만 바꾼다 (configs/draft_variants.yaml). base 는 기본 시안")
    r.add_argument("--dry-run", action="store_true", help="API를 호출하지 않고 요청만 출력")
    r.set_defaults(func=cmd_render)

    q = sub.add_parser("score", help="초안을 채점해 통과·다시 뽑기·사람 검토를 판정한다 (글 모델)")
    q.add_argument("--episode", default="product_intro")
    q.add_argument("--scene", type=int, default=None, help="장면 번호. 적지 않으면 모든 장면")
    q.add_argument("--all", action="store_true", help="장면·모드·시안마다 가장 최근 것만이 아니라 성공한 초안을 모두")
    q.add_argument("--dry-run", action="store_true", help="호출하지 않고 보내는 글만 출력")
    q.set_defaults(func=cmd_score)

    cs = sub.add_parser("consistency", help="생성한 장면의 정지 화면을 레퍼런스 옆에 놓고 점검표를 만든다")
    cs.add_argument("--episode", default="product_intro")
    cs.add_argument("--all", action="store_true", help="장면·모드마다 가장 최근 것만이 아니라 성공한 실행을 모두")
    cs.set_defaults(func=cmd_consistency)

    a = sub.add_parser("assemble", help="장면 영상을 이어 붙여 초안 한 편을 만든다 (비용 없음)")
    a.add_argument("--episode", default="product_intro")
    a.add_argument("--pick", action="append", metavar="장면=RUN_ID",
                   help="장면에 쓸 실행을 고른다. 예: --pick 2=20261120-101500. 기본은 가장 최근의 성공한 실행")
    a.add_argument("--name", default=None, help="결과 파일 이름(확장자 없이). 기본은 레시피의 output_name")
    a.add_argument("--dry-run", action="store_true", help="FFmpeg 를 실행하지 않고 계획과 명령만 출력")
    a.set_defaults(func=cmd_assemble)

    ap = sub.add_parser("approve", help="올릴 한 편을 점검하고 사람의 승인을 기록한다 (11장)")
    ap.add_argument("--episode", default="product_intro")
    ap.add_argument("--by", default=None, help="승인하는 사람의 이름. 없으면 점검만 보여 준다")
    ap.add_argument("--reject", action="store_true", help="돌려보낸다")
    ap.add_argument("--note", default=None, help="남길 말")
    ap.add_argument("--title", default=None, help="올릴 제목. 기본은 소재 요약의 title_ko")
    ap.set_defaults(func=cmd_approve)

    pb = sub.add_parser("publish", help="승인된 한 편을 YouTube 에 비공개로 올린다 (11장)")
    pb.add_argument("--episode", default="product_intro")
    pb.add_argument("--title", default=None, help="제목. 기본은 소재 요약의 title_ko")
    pb.add_argument("--again", action="store_true", help="이미 올린 파일을 한 번 더 올린다")
    pb.add_argument("--dry-run", action="store_true", help="올리지 않고 보낼 요청만 출력")
    pb.set_defaults(func=cmd_publish)

    v = sub.add_parser("voice", help="내레이션을 줄마다 만들어 조립한 한 편에 입힌다 (10장)")
    v.add_argument("--episode", default="product_intro")
    v.add_argument("--scene", type=int, default=None, help="한 장면의 줄만 만든다. 기본은 전체")
    v.add_argument("--force", action="store_true", help="글과 목소리가 그대로인 줄도 다시 만든다")
    v.add_argument("--mix-only", action="store_true", help="새로 만들지 않고 있는 소리로 다시 섞는다 (비용 없음)")
    v.add_argument("--dry-run", action="store_true", help="호출하지 않고 줄과 요청만 출력")
    v.set_defaults(func=cmd_voice)

    mu = sub.add_parser("music", help="배경 음악을 한 곡 만들어 조립한 한 편에 입힌다 (10장)")
    mu.add_argument("--episode", default="product_intro")
    mu.add_argument("--clip", action="store_true", help="30초 클립 모델로 만든다. 싸게 분위기를 들어 볼 때")
    mu.add_argument("--mix-only", action="store_true", help="새로 만들지 않고 있는 소리로 다시 섞는다 (비용 없음)")
    mu.add_argument("--dry-run", action="store_true", help="호출하지 않고 프롬프트만 출력")
    mu.set_defaults(func=cmd_music)

    b = sub.add_parser("bible", help="제품 바이블을 점검한다 (비용 없음)")
    b.add_argument("--product", default=None, help="한 제품만 볼 때. 기본은 전체")
    b.set_defaults(func=cmd_bible)

    s = sub.add_parser("sheet", help="제품 레퍼런스 시트 후보를 만들거나, 고른 후보를 기록한다")
    s.add_argument("--product", default="moalab_aqua_serum")
    s.add_argument("--views", default=None, help="만들 방향. 쉼표로 나눈다. 기본은 레시피의 전체")
    s.add_argument("--dry-run", action="store_true", help="호출하지 않고 계획과 프롬프트만 출력")
    s.add_argument("--approved-by", default=None, help="타사 제품의 이미지를 만들 때 승인한 사람")
    s.add_argument("--select", action="append", metavar="버전 또는 방향=버전",
                   help="사람이 고른 후보. 예: --select v002 (전체) --select label=v001 (한 방향)")
    s.add_argument("--by", default=None, help="--select 와 함께. 고른 사람")
    s.add_argument("--note", default=None, help="--select 와 함께. 고른 이유")
    s.set_defaults(func=cmd_sheet)

    bf = sub.add_parser("brief", help="원문에서 소재 요약의 초안을 만든다 (글 모델)")
    bf.add_argument("--episode", default="product_intro")
    bf.add_argument("--type", dest="source_type", default="idea", choices=["idea", "own_blog", "own_video_script"])
    bf.add_argument("--format", default="product_intro")
    bf.add_argument("--products", default="", help="나오는 제품 id. 쉼표로 여럿")
    bf.add_argument("--origin", default=None, help="블로그 글이나 영상의 주소, 파일 경로")
    bf.add_argument("--idea", default=None, help="아이디어 한 줄. 없으면 sources/<편>.txt 를 읽는다")
    bf.add_argument("--owner-confirmed", action="store_true", help="내가 쓴 것이거나 쓸 권리가 있는 소재임을 확인했다")
    bf.add_argument("--dry-run", action="store_true", help="호출하지 않고 보내는 글만 출력")
    bf.set_defaults(func=cmd_brief)

    sc = sub.add_parser("script", help="소재 요약에서 장면 사양의 초안을 만든다 (글 모델)")
    sc.add_argument("--episode", default="product_intro")
    sc.add_argument("--dry-run", action="store_true", help="호출하지 않고 보내는 글만 출력")
    sc.set_defaults(func=cmd_script)

    sm = sub.add_parser("sample", help="견본의 편 하나(제품, 소재 요약, 장면)를 지금 프로젝트로 가져온다 (비용 없음)")
    sm.add_argument("--episode", default=None, help="가져올 편. 적지 않으면 견본에 있는 편을 보여 준다")
    sm.set_defaults(func=cmd_sample)

    u = sub.add_parser("reuse", help="다른 프로젝트에서 같은 프롬프트로 만든 영상을 가져온다 (비용 없음)")
    u.add_argument("--from", dest="source", default="sample", help="가져올 곳. 프로젝트 이름. 기본은 견본(sample)")
    u.add_argument("--episode", default="product_intro")
    u.add_argument("--dry-run", action="store_true", help="복사하지 않고 무엇을 가져올 수 있는지만 본다")
    u.set_defaults(func=cmd_reuse)

    k = sub.add_parser("cost", help="실행 기록을 모아 비용 장부와 오류 기록을 만든다")
    k.add_argument("--episode", default=None, help="한 편만 볼 때. 기본은 전체")
    k.add_argument("--billed", type=float, default=None, help="결제 화면에서 본 실제 청구액(USD)을 적는다")
    k.add_argument("--note", default=None, help="--billed 와 함께 남길 메모")
    k.set_defaults(func=cmd_cost)
    return parser


def available_commands() -> set[str]:
    """실제로 등록된 명령 이름. 공정 지도의 '있음/없음' 표시는 여기서 나온다."""
    parser = build_parser()
    for action in parser._subparsers._group_actions:  # noqa: SLF001
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            return set(action.choices)
    return set()


def cmd_sample(args: argparse.Namespace) -> int:
    """견본의 편을 지금 프로젝트로 복사한다. 이미 있는 것은 덮어쓰지 않는다."""
    from ass import authoring
    from ass.settings import SAMPLE_DIR

    if not args.episode:
        mine = authoring.episode_ids(EXAMPLE_DIR)
        print("견본에 있는 편:")
        for name in authoring.sample_episode_ids(SAMPLE_DIR):
            print(f"  {name:<22}{'(이 프로젝트에 있다)' if name in mine else ''}")
        print("가져오기: ass sample --episode 이름")
        return 0
    try:
        done = authoring.import_sample_episode(EXAMPLE_DIR, args.episode)
    except authoring.InputError as exc:
        print(f"[막힘] {exc}")
        return 4
    for what, state in done:
        print(f"  {state:<5} {what}")
    print(f"견본의 편 {args.episode} 을 가져왔다. 이미 있는 것은 그대로 두었다. 레퍼런스 이미지는 가져오지 않는다(5장의 순서로 만든다).")
    print(f"다음: ass compile --episode {args.episode}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    """내 프로젝트 폴더를 만들고 현재 프로젝트로 삼는다."""
    from ass import authoring, settings

    try:
        folder = authoring.init_project(args.name)
    except authoring.InputError as exc:
        print(f"[막힘] {exc}")
        return 4
    settings.write_prefs({"project": args.name})
    print(f"프로젝트를 만들었다: {folder}")
    print("  product_bible.yaml   제품        콘솔 [입력] → 제품 등록")
    print("  source_briefs/       소재 요약    콘솔 [입력] → 소재 입력")
    print("  episodes/            장면        콘솔 [입력] → 장면 작성")
    print("  assets/products/     사진과 고른 레퍼런스")
    print("  outputs/             이 프로젝트의 산출물")
    print(f"현재 프로젝트: {args.name}. 이제부터 명령과 콘솔이 이 폴더를 쓴다. 견본으로 돌아가려면 ass project sample")
    return 0


def cmd_project(args: argparse.Namespace) -> int:
    """현재 프로젝트를 보여 주거나 바꾼다."""
    from ass import settings

    names = settings.list_projects()
    if args.name:
        if args.name != settings.SAMPLE_NAME and args.name not in names:
            print(f"[막힘] 없는 프로젝트: {args.name}. 있는 것: {', '.join(names) or '없음'}. 새로 만들려면 ass init {args.name}")
            return 4
        settings.write_prefs({"project": args.name})
        folder, outputs = settings.project_paths(args.name)
        print(f"현재 프로젝트: {args.name}\n  작업 폴더: {folder}\n  산출물: {outputs}")
        return 0
    current = settings.resolve_project()
    for name in [settings.SAMPLE_NAME] + names:
        folder, _ = settings.project_paths(name)
        note = " (책의 견본. 고치지 않는다)" if name == settings.SAMPLE_NAME else ""
        print(f"{'*' if name == current else ' '} {name:<20}{folder}{note}")
    print("바꾸기: ass project 이름 · 새로 만들기: ass init 이름 · 한 번만 다른 곳에서: ass --project 이름 명령")
    return 0


def _run_in_project(name: str, argv: list[str]) -> int:
    """`--project 이름` 은 그 프로젝트를 가리키는 환경 변수를 주고 같은 명령을 다시 실행한다.

    작업 폴더는 프로그램이 시작할 때 한 번 정해지므로, 도중에 바꾸지 않고 새로 시작한다.
    """
    import subprocess

    from ass import settings

    if name != settings.SAMPLE_NAME and name not in settings.list_projects():
        print(f"[막힘] 없는 프로젝트: {name}. 새로 만들려면 ass init {name}")
        return 4
    rest, skip = [], False
    for arg in argv:
        if skip:
            skip = False
        elif arg == "--project":
            skip = True
        elif not arg.startswith("--project="):
            rest.append(arg)
    env = dict(os.environ, ASS_PROJECT=name)
    return subprocess.call([sys.executable, "-m", "ass", *rest], env=env)


def main(argv: list[str] | None = None) -> int:
    _setup()
    argv = sys.argv[1:] if argv is None else list(argv)
    args = build_parser().parse_args(argv)
    from ass import settings

    if getattr(args, "project", None) and args.project != settings.PROJECT:
        return _run_in_project(args.project, argv)
    if settings.PROJECT != settings.SAMPLE_NAME and args.command not in ("init", "project", "console", "doctor"):
        print(f"[프로젝트 {settings.PROJECT}] {settings.PROJECT_DIR}", flush=True)
    try:
        return int(args.func(args))
    except CompileError as exc:      # 가드가 막은 것은 오류가 아니라 정상 동작이다
        print(f"[막힘] {exc}")
        return 4


if __name__ == "__main__":
    raise SystemExit(main())

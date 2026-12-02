# 장 ↔ 코드 ↔ 산출물 대응표

부록 D(기존 원고 코드와 개정판 코드 대응표)의 원천이다. 개정판 패키지는 `ass`, 기존 원고 패키지는 `acs`다. 모듈 이름은 그대로 옮긴다. “상태”가 `있음`인 것만 저장소에 있다.
나머지는 해당 장을 쓸 때 만든다. 빈 골격 파일을 미리 만들지 않는다.

| 장 | 모듈·파일 | 장의 산출물 | 기존 원고(`autonomous-content-studio`) | 상태 |
|---|---|---|---|---|
| 1 | `ass/workflow.py`, `ass/console.py`, `ass/console_model.py`, `ass/cli.py` (`ass map`, `ass stack`, `ass console`), `configs/workflow.yaml`, `configs/models.yaml` | docs/workflow_map.md, README.md | README, 1·2장의 자율화 레벨 | 있음 |
| 2 | `ass/doctor.py` (`ass doctor`), `ass/production/omni_client.py`, `run_record.py`, `ass/cli.py` (`ass render --prompt`), `scripts/ch02_first_call.py` | docs/setup.md, first_render.mp4, first_render.api_run.json | 없음(자리표시자) | 있음(미실행) |
| 3 | `ass/production/grammar.py`, `examples/moalab_skincare/`, `configs/production_spec.yaml` 의 formats·grammar | series_bible.md, 장면 사양 3개 | `configs/production_spec.yaml` 의 templates | 있음(초안) |
| 4 | `ass/production/assembler.py` (`ass assemble`), `ass/production/retry.py`, `ass/ledger.py` (`ass cost`), `ass/guards/cost_guard.py`, `configs/assemble_recipe.yaml`, `configs/retry_policy.yaml` | draft_45s.mp4, cost_ledger.csv, error_log.md | `acs/guards/cost_guard.py` | 있음(실제 영상으로는 미실행) |
| 5 | `ass/production/product_bible.py`, `bible_lint.py` (`ass bible`), `image_client.py`, `reference_sheet.py` (`ass sheet`), `configs/bible_rules.yaml`, `configs/reference_sheet.yaml` | product_bible.yaml, reference_manifest.json | 없음 (신규) | 있음(실제 호출은 미실행) |
| 6 | `ass/production/source_brief.py`, `scene_spec.py`, `scene_compiler.py`, `claims_guard.py` (대본 생성 `script_agent.py` 는 아직 없음) | source_brief, scene_spec.schema.json, scene_compiler.py, tests/ | `acs/production/spec.py`, `script_agent.py`, `veo_prompt_agent.py` | 있음(초안) |
| 7 | `ass/production/gen_mode.py`, `consistency.py` (`ass consistency`), `ass/authoring.py` 의 견본 가져오기 (`ass sample`), `configs/generation_modes.yaml` | 실행 기록의 mode·inputs, mode_experiment.csv, consistency_report.md | — | 코드 있음. 레퍼런스 모드의 실제 호출은 아직 |
| 8 | `ass/production/quality.py` (`ass score`), `ass render --final`·`--variant`, `configs/quality_policy.yaml`, `draft_variants.yaml`, 편 예산(`ass/cli.py`) | quality.json, quality_report.md | `quality_score` | 코드 있음. 360p 초안과 채점은 실제 호출 확인(2026-11-28). 본 생성은 아직 |
| 9 | `ass/production/connect.py`, `ass render --first-frame-from`·`--extend`, 콘솔의 “장면 잇기” | 뽑은 프레임, 연장한 영상 | 없음 (신규) | 연장은 실제 호출 확인(2026-11-29). 마지막 프레임에서 시작하기는 아직 |
| 10 | `ass/production/audio.py`, `configs/audio_policy.yaml`, `ass voice`, `ass music` | 내레이션(줄마다), 배경 음악, 섞기 | 없음 (신규) | 실제 호출 확인(2026-11-30) |
| 11 | `assemble_recipe.yaml` 의 `captions`, `ass/production/release.py`, `configs/publish_policy.yaml`, `ass approve`, `ass publish` | 자막을 입힌 한 편, approval.json, release_manifest.json | `publish_router` 의 일부 | 승인과 업로드는 실제 확인(2026-12-01). 자막 입히기는 아직 |
| 12 | (코드 없음. 1~11장의 기록으로 쓴다) | 사람이 서는 자리, 한 편의 비용과 사람 시간 |  |  |

2026-11-28: 책의 범위를 2부 12장으로 줄였다. 대화형 편집(옛 9장)과 3~5부(센서, 정책, 주간 계획, 판단 로그, 발행 라우터, 다국어, 성과 분석, 위험 등급, 대시보드)의 모듈은 만들지 않는다. 기존 원고의 해당 코드는 `autonomous-content-studio` 에 그대로 있다.

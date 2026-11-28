"""quality — 초안 채점과 판정 (8장).

글 모델(Gemini)에게 영상과 레퍼런스, 장면 사양을 주고 항목마다 본 것과 표시를 받는다. 판정은 정책 파일의 규칙으로 프로그램이 낸다.

    interaction = client.interactions.create(
        model="gemini-3.8-flash",
        input=[{"type": "video", "data": base64, "mime_type": "video/mp4"},
               {"type": "image", "data": base64, "mime_type": "image/jpeg"},
               {"type": "text", "text": "…"}],
        system_instruction="…", generation_config={"temperature": 0.0},
        response_format={JSON 스키마},
    )

공식 문서로 확인한 것(2026-11-26): 영상 항목의 모양(type, data 또는 uri, mime_type), 기본 초당 1프레임, 소리도 읽는다,
response_format 에 JSON 스키마를 주는 예(오디오 이해 안내). 확인하지 못한 것: 3.8 Flash 에서 영상과 스키마를 함께 준 실제 호출.
그래서 답은 스키마가 지켜졌다고 믿지 않고 다시 검사한다.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

MARKS = ("ok", "minor", "fail", "unsure")
VERDICTS = ("pass", "redraft", "human_review")


class ItemResult(BaseModel):
    id: str
    name_ko: str
    mark: str
    seen_ko: str = ""
    at_s: float | None = None


class Judgement(BaseModel):
    verdict: str
    reasons: list[str]
    items: list[ItemResult]
    overall_ko: str = ""


def items_for(policy: dict[str, Any], has_products: bool) -> list[dict[str, Any]]:
    return [i for i in policy["items"] if i["applies"] == "always" or has_products]


def response_schema(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "object", "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string", "enum": [i["id"] for i in items]},
            "mark": {"type": "string", "enum": list(MARKS)},
            "seen_ko": {"type": "string"},
            "at_s": {"type": "number"}}, "required": ["id", "mark", "seen_ko"]}},
        "overall_ko": {"type": "string"}}, "required": ["items", "overall_ko"]}


def build_prompt(scene: Any, products: list[Any], facts: dict[str, str], items: list[dict[str, Any]],
                 reference_notes: list[str], exclusions: list[str]) -> str:
    """채점할 것을 영어로 적는다. 답의 seen_ko 만 우리말이다."""
    lines = [f"Check this {scene.duration_s}-second vertical video against the specification below.", ""]
    if products:
        lines.append("Products that must appear exactly as described:")
        for p in products:
            lines.append(f"- {p.name_en}: {p.appearance_en}. Label text: \"{p.label_text or ''}\"")
        lines += (reference_notes or ["No reference images are attached. Compare with the descriptions only."]) + [""]
    lines.append("What each segment must show:")
    for beat in scene.beats:
        lines.append(f"[{beat.start_s}-{beat.end_s}s] {beat.visual_en or beat.visual_ko}")
    lines.append("")
    if facts:
        lines.append("Facts the video may rely on (anything beyond these is an added claim):")
        lines += [f"- {text}" for text in facts.values()] + [""]
    lines.append("Must not appear: " + ". ".join(e.rstrip(".") for e in exclusions + ["No speech, narration or voice-over"]) + ".")
    lines += ["", "Answer one entry per item id. mark is one of: ok, minor, fail, unsure.",
              "Use ok when you describe no problem. Use minor or fail only when seen_ko names a specific problem.",
              "at_s is the second where the problem is clearest (omit when mark is ok).", "Items:"]
    lines += [f"- {i['id']}: {i['question_en']}" for i in items]
    lines += ["", 'JSON shape: {"items": [{"id": "...", "mark": "...", "seen_ko": "...", "at_s": 0}], "overall_ko": "..."}']
    return "\n".join(lines)


def build_request(prompt: str, video_path: str | Path, image_paths: list[str | Path], *, model: str,
                  system_instruction: str, temperature: float, schema: dict[str, Any] | None) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [{"type": "video", "data": base64.b64encode(Path(video_path).read_bytes()).decode("ascii"),
                                    "mime_type": "video/mp4"}]
    for path in image_paths:
        mime = "image/png" if str(path).lower().endswith(".png") else "image/jpeg"
        parts.append({"type": "image", "data": base64.b64encode(Path(path).read_bytes()).decode("ascii"), "mime_type": mime})
    parts.append({"type": "text", "text": prompt})
    request: dict[str, Any] = {"model": model, "input": parts, "system_instruction": system_instruction.strip(),
                               "generation_config": {"temperature": float(temperature)}}
    if schema:
        request["response_format"] = schema
    return request


def summarize_request(request: dict[str, Any]) -> dict[str, Any]:
    """기록용. 영상과 이미지의 본문은 남기지 않는다."""
    out = {k: v for k, v in request.items() if k != "input"}
    out["input"] = [{"type": p["type"], "mime_type": p.get("mime_type"), "base64_chars": len(p["data"])} if "data" in p
                    else {"type": "text", "chars": len(p["text"])} for p in request["input"]]
    return out


def judge(answer: dict[str, Any] | None, items: list[dict[str, Any]], policy: dict[str, Any], *,
          has_competitor: bool = False) -> Judgement:
    """모델의 답을 검사하고 정책의 규칙으로 판정한다. 답이 모자라면 사람 검토로 보낸다."""
    rule = policy["verdict"]
    got = {}
    for entry in (answer or {}).get("items") or []:
        if isinstance(entry, dict) and entry.get("id"):
            got[str(entry["id"])] = entry
    results, reasons = [], []
    for item in items:
        entry = got.get(item["id"])
        mark = str((entry or {}).get("mark", "")).strip().lower()
        if mark not in MARKS:
            reasons.append(f"{item['name_ko']}: 답이 없거나 읽을 수 없다")
            mark = "unsure"
        at = (entry or {}).get("at_s")
        results.append(ItemResult(id=item["id"], name_ko=item["name_ko"], mark=mark, seen_ko=str((entry or {}).get("seen_ko", "")),
                                  at_s=float(at) if isinstance(at, (int, float)) and mark != "ok" else None))
    human = [r for r in results if r.mark == "unsure"] + [r for r in results if r.mark == "fail" and r.id in rule["human_items"]]
    fails = [r for r in results if r.mark == "fail" and r.id not in rule["human_items"]]
    minors = [r for r in results if r.mark == "minor"]
    if answer is None:
        verdict, reasons = "human_review", ["모델의 답을 읽지 못했다"]
    elif human or (has_competitor and rule.get("competitor_always_human")):
        verdict = "human_review"
        reasons += [f"{r.name_ko}: {'판단하지 못했다' if r.mark == 'unsure' else '어긋났다. 사람이 먼저 본다'}" for r in human
                    if f"{r.name_ko}: 답이 없거나 읽을 수 없다" not in reasons]
        if has_competitor and rule.get("competitor_always_human"):
            reasons.append("타사 제품이 나오는 장면이다")
    elif fails or len(minors) > int(rule["max_minor"]):
        verdict = "redraft"
        reasons += [f"{r.name_ko}: 어긋났다" for r in fails]
        if len(minors) > int(rule["max_minor"]):
            reasons.append(f"조금 어긋난 항목이 {len(minors)}개다 (기준 {rule['max_minor']}개까지)")
    else:
        verdict = "pass"
        reasons += [f"{r.name_ko}: 조금 어긋났다" for r in minors]
    return Judgement(verdict=verdict, reasons=reasons, items=results, overall_ko=str((answer or {}).get("overall_ko", "")))


def latest(quality_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """장면과 실행마다 가장 최근의 채점 하나. 키는 (scene_id, run_id)."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for path in sorted(quality_dir.glob("*.quality.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if doc.get("status") == "ok":
            if doc.get("verdict") == "edit":          # 2026-11-28 이전 기록의 이름
                doc["verdict"] = "redraft"
            found[(doc["scene_id"], doc["run_id"])] = doc
    return found


def report_markdown(episode: str, docs: list[dict[str, Any]], policy: dict[str, Any]) -> str:
    names = policy["verdict"]["names_ko"]
    lines = [f"# 초안 채점 — {episode}", "",
             "모델이 항목마다 본 것을 적고, 판정은 `configs/quality_policy.yaml`의 규칙으로 프로그램이 냈다.",
             "통과는 조립에 쓸 후보라는 뜻이다. 공개는 사람이 승인한다.", "",
             "| 장면 | 실행 | 모드 | 시안 | 판정 | 까닭 |", "|---|---|---|---|---|---|"]
    for d in docs:
        lines.append(f"| {d['scene_id']} | {d['run_id']} | {d.get('mode', 'text')} | {d.get('variant') or '—'} | "
                     f"{names[d['verdict']]} | {'; '.join(d['reasons']) or '—'} |")
    for d in docs:
        lines += ["", f"## {d['scene_id']} · {d['run_id']} · {names[d['verdict']]}", "", "| 항목 | 표시 | 초 | 모델이 본 것 |", "|---|---|---|---|"]
        for item in d["items"]:
            at = "" if item.get("at_s") is None else f"{item['at_s']:g}"
            lines.append(f"| {item['name_ko']} | {item['mark']} | {at} | {item.get('seen_ko', '')} |")
        if d.get("overall_ko"):
            lines += ["", d["overall_ko"]]
        lines += ["", "사람이 본 것: ", "모델의 표시와 다른 항목: "]
    return "\n".join(lines) + "\n"

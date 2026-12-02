"""11장: 승인과 업로드.

승인은 올릴 파일의 sha256 과 제목, 설명에 묶인다. 승인한 뒤에 셋 가운데 하나라도 바뀌면 그 승인으로는 올릴 수 없다.

    # YouTube Data API v3, videos.insert (part="snippet,status")
    youtube.videos().insert(part="snippet,status", body=body, notifySubscribers=False,
                            media_body=MediaFileUpload(path, mimetype="video/*", resumable=True))

공식 문서에서 확인한 것(2026-11-30, 문서의 갱신일 2026-11-23): videos.insert 는 OAuth 가 필요하다(youtube.upload 범위).
할당량은 업로드 전용으로 하루 100번, 한 번에 1. status.privacyStatus 를 빼면 public 이다. insert 에서 정할 수 있는 것에
status.selfDeclaredMadeForKids 와 status.containsSyntheticMedia 가 있다. 제목 100자, 설명 5000바이트, 태그 합계 500자.
확인하지 못한 것: 이 저장소에서 실제 업로드. 세로 영상이 Shorts 로 분류되는 조건(API 문서에 없다).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


class ReleaseError(Exception):
    """승인하거나 올릴 수 없다."""


class Check(BaseModel):
    name: str
    ok: bool
    blocking: bool = False             # True 인데 ok 가 아니면 승인할 수 없다
    note: str = ""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def target(out_dir: Path, draft_name: str, mixed_name: str) -> tuple[Path, bool]:
    """올릴 파일. 소리를 입힌 한 편이 있으면 그것, 없으면 조립한 한 편. 둘째 값은 소리를 입혔는가."""
    mixed = out_dir / f"{mixed_name}.mp4"
    return (mixed, True) if mixed.is_file() else (out_dir / f"{draft_name}.mp4", False)


def run_checks(*, video: Path, mixed: bool, duration_s: float | None, assembly: dict[str, Any], draft: Path,
               spec: dict[str, Any], verdicts: dict[tuple[str, str], dict[str, Any]], verdict_names: dict[str, str],
               third_party: dict[str, str | None], policy: dict[str, Any]) -> list[Check]:
    """사람이 승인하기 전에 프로그램이 볼 수 있는 것을 본다. 막는 것은 적고, 나머지는 알린다."""
    episode = spec["episode"]
    checks = [Check(name="올릴 파일", ok=video.is_file(), blocking=True, note=video.name if video.is_file() else f"{video.name} 이 없다")]
    if duration_s is not None:
        low, high, hard = episode["total_duration_s"]["min"], episode["total_duration_s"]["max"], episode["hard_max_s"]
        checks.append(Check(name="길이 상한", ok=duration_s <= hard, blocking=True, note=f"{duration_s:.2f}초 (상한 {hard}초)"))
        checks.append(Check(name="목표 길이", ok=low <= duration_s <= high, note=f"{duration_s:.2f}초 (목표 {low}~{high}초)"))
    checks.append(Check(name="소리", ok=mixed, note="내레이션과 음악을 입힌 한 편" if mixed else "조립한 한 편 그대로다. 내레이션과 음악이 없다"))
    if mixed and draft.is_file() and draft.stat().st_mtime > video.stat().st_mtime:
        checks.append(Check(name="조립과 소리의 순서", ok=False, note="소리를 입힌 뒤에 조립을 다시 했다. [작업] → 소리 다시 섞기"))
    for clip in assembly.get("clips", []):
        scene, run = clip["scene_id"], clip.get("run_id")
        height = (clip.get("info") or {}).get("height")
        doc = verdicts.get((scene, run or ""))
        verdict = verdict_names.get(doc["verdict"], doc["verdict"]) if doc else "채점 기록 없음"
        size = "" if height is None else f" · 높이 {height}"
        checks.append(Check(name=f"장면 {scene}", ok=bool(doc and doc["verdict"] == "pass"),
                            note=f"실행 {run or '없음'}{size} · 채점: {verdict}"))
    for scene, approver in third_party.items():
        checks.append(Check(name=f"타사 제품 장면 {scene}", ok=bool(approver), blocking=True,
                            note=f"승인: {approver}" if approver else "생성할 때 승인한 사람의 기록이 없다"))
    checks.append(Check(name="자막", ok=bool(assembly.get("captions_burned")),
                        note="그림에 입혔다" if assembly.get("captions_burned") else "입히지 않았다 (assemble_recipe.yaml 의 captions.burn)"))
    yt = policy["youtube"]
    checks.append(Check(name="AI 공시", ok=True, note=f"containsSyntheticMedia = {str(yt['contains_synthetic_media']).lower()} 로 올린다"))
    checks.append(Check(name="공개 범위", ok=yt["privacy_status"] in ("private", "unlisted"), blocking=True, note=yt["privacy_status"]))
    return checks


def blocked(checks: list[Check]) -> list[Check]:
    return [c for c in checks if c.blocking and not c.ok]


def load_approval(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def approval_state(approval: dict[str, Any] | None, video: Path, meta: dict[str, Any] | None = None) -> tuple[bool, str]:
    """이 승인으로 이 파일을, 이 제목과 설명으로 올려도 되는가."""
    if not approval:
        return False, "승인 기록이 없다"
    if approval.get("decision") != "approved":
        return False, f"돌려보낸 기록이다: {approval.get('note') or '사유 없음'}"
    if not video.is_file():
        return False, f"{video.name} 이 없다"
    if approval.get("sha256") != sha256_file(video):
        return False, "승인한 뒤에 파일이 바뀌었다. 다시 보고 승인한다"
    if meta is not None and "title" in approval and (approval["title"], approval.get("description")) != (meta["title"], meta["description"]):
        return False, f"승인한 뒤에 제목이나 설명이 바뀌었다 (승인한 제목: {approval['title']}). 다시 보고 승인한다"
    return True, f"{approval['approved_by']} 이(가) {approval['at']} 에 승인"


def metadata(*, title: str, promise: str, policy: dict[str, Any]) -> dict[str, Any]:
    """제목, 설명, 태그. 한도를 넘으면 ReleaseError."""
    yt, limits = policy["youtube"], policy["limits"]
    title = title.strip()
    description = "\n\n".join(t for t in (promise.strip(), yt["description_footer_ko"].strip()) if t)
    tags = list(yt["tags"])
    if not title:
        raise ReleaseError("제목이 없다. 소재 요약의 title_ko 를 적거나 --title 로 준다")
    if len(title) > limits["title_max_chars"]:
        raise ReleaseError(f"제목이 {len(title)}자다. {limits['title_max_chars']}자까지다")
    if "<" in title + description or ">" in title + description:
        raise ReleaseError("제목과 설명에 < 와 > 는 쓸 수 없다")
    if len(description.encode("utf-8")) > limits["description_max_bytes"]:
        raise ReleaseError(f"설명이 {limits['description_max_bytes']}바이트를 넘는다")
    if len(",".join(f'"{t}"' if " " in t else t for t in tags)) > limits["tags_max_chars"]:
        raise ReleaseError(f"태그의 합계가 {limits['tags_max_chars']}자를 넘는다")
    return {"title": title, "description": description, "tags": tags}


def youtube_body(meta: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    yt = policy["youtube"]
    if yt["privacy_status"] not in ("private", "unlisted"):
        raise ReleaseError("공개 범위는 private 이나 unlisted 만 받는다. 공개는 YouTube Studio 에서 사람이 한다")
    return {
        "snippet": {"title": meta["title"], "description": meta["description"], "tags": meta["tags"],
                    "categoryId": str(yt["category_id"]), "defaultLanguage": yt["default_language"]},
        "status": {"privacyStatus": yt["privacy_status"], "selfDeclaredMadeForKids": bool(yt["made_for_kids"]),
                   "containsSyntheticMedia": bool(yt["contains_synthetic_media"])},
    }


def upload(video: Path, body: dict[str, Any], *, secrets: Path, token: Path, notify: bool = False) -> dict[str, Any]:
    """YouTube 에 올린다. 처음에는 브라우저가 열려 채널 주인의 동의를 받는다. 받은 토큰은 token 에 둔다."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError:
        raise ReleaseError("업로드에 쓰는 패키지가 없다. pip install google-api-python-client google-auth-oauthlib") from None
    if not secrets.is_file():
        raise ReleaseError(f"OAuth 클라이언트 파일이 없다: {secrets}. Google Cloud 콘솔에서 YouTube Data API v3 를 켜고 "
                           "OAuth 클라이언트(데스크톱 앱)를 만들어 내려받은 JSON 을 이 이름으로 둔다")
    creds = Credentials.from_authorized_user_file(str(token), SCOPES) if token.is_file() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        creds = InstalledAppFlow.from_client_secrets_file(str(secrets), SCOPES).run_local_server(port=0)
        token.write_text(creds.to_json(), encoding="utf-8")
    youtube = build("youtube", "v3", credentials=creds)
    request = youtube.videos().insert(part="snippet,status", body=body, notifySubscribers=notify,
                                      media_body=MediaFileUpload(str(video), mimetype="video/*", resumable=True))
    response = None
    while response is None:
        _, response = request.next_chunk()
    return response


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")

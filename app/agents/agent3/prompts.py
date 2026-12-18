"""Impact-only proposal prompt. Approved negotiation drafts use a code template."""

import json
import os
from pathlib import Path

from dotenv import dotenv_values

from app.agents.agent3.activity_effort import activity_evidence
from app.agents.agent3.wbs_evidence import build_wbs_evidence
from schema.schemas import Agent3Input

LEGACY_PROMPT_VERSION = "a3-impact-v0.5"
WBS_PROMPT_VERSION = "a3-wbs-v1"
GRADED_PROMPT_VERSION = "a3-wbs-v2"
EXTENDED_ROLE_PROMPT_VERSION = "a3-wbs-v3"
ACTIVITY_PROMPT_VERSION = "a3-wbs-v4"
BASE_ROLES = frozenset({"PM", "UX", "FE", "BE", "QA"})


PRICING_RULE = ("금액·단가·합계·부가세는 서버 계산기가 등록된 단가표로 계산한다. "
                "단가표·적용 단가·견적 산정 기준·계산 정책 부족은 보고하지 않는다. "
                "roles_with_rates에 없는 직군의 단가 부재나 정하지 못한 투입 등급만 보고한다.")


def available_card_roles(card) -> set[str]:
    return set(card.get("rates") or {}) | set(card.get("grade_rates") or {})
DEFAULT_PROMPT_VERSION = LEGACY_PROMPT_VERSION
PROMPT_DIR = Path(__file__).parent / "prompts"
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE_VERSION = "a3-internal-v0.1"


def configured_prompt_version() -> str:
    value = os.getenv("AGENT3_PROMPT_VERSION", "").strip()
    if value:
        return value
    env_path = REPOSITORY_ROOT / ".env"
    if env_path.is_file():
        value = str(dotenv_values(env_path).get("AGENT3_PROMPT_VERSION") or "").strip()
        if value:
            return value
    return DEFAULT_PROMPT_VERSION


def available_prompt_versions() -> tuple[str, ...]:
    return tuple(sorted(path.stem for path in PROMPT_DIR.glob("a3-*.txt")))


def load_prompt(prompt_version: str | None = None) -> str:
    version = (prompt_version or configured_prompt_version()).strip()
    available = available_prompt_versions()
    if version not in available:
        raise ValueError(f"Unknown Agent 3 prompt version '{version}'. Available: {', '.join(available)}")
    return (PROMPT_DIR / f"{version}.txt").read_text(encoding="utf-8")


PROMPT_VERSION = configured_prompt_version()
PLAN_SYSTEM = load_prompt(PROMPT_VERSION)


def uses_wbs_estimation(prompt_version: str) -> bool:
    return prompt_version.startswith("a3-wbs-")


def prompt_version_for_card(card) -> str:
    """백엔드 단가표(등급·확장 직군)는 활동별 시간 산정(v4)을 쓴다. v2·v3는 비교·이전 결과 확인용으로 남긴다."""
    if available_card_roles(card) - BASE_ROLES or card.get("grade_rates"):
        return ACTIVITY_PROMPT_VERSION
    return PROMPT_VERSION


def effort_standard(card=None):
    """Keep the legacy fingerprint and version the WBS estimation policy."""
    version = prompt_version_for_card(card or {})
    if uses_wbs_estimation(version):
        system = PLAN_SYSTEM if version == PROMPT_VERSION else load_prompt(version)
        return {"mode": "wbs", "prompt_version": version, "system": system}
    from app.agents.agent3.effort import load_effort_rules
    return load_effort_rules()


ESTIMATE_SYSTEM = PLAN_SYSTEM
DRAFT_TEMPLATE = "[요약] {summary}\n[범위 판단과 근거] {scope}\n[작업·공수·일정] {impact}\n[금액] {cost}\n[확인 필요 사항] {open_questions}"


def build_user_prompt(inp: Agent3Input, schedule_context=None, *, prompt_version=None, wbs_evidence=None, grade_rates=None, available_roles=None, priced_roles=None) -> str:
    version = prompt_version or PROMPT_VERSION
    reviews = {review.item_id: review for review in inp.pm_review.items} if inp.pm_review else {}
    payload = {
        "estimation_context": {"purpose": "pre_approval_quote", "billing_authorized": False,
            "selected_by": "pm_review" if inp.pm_review else "supervisor"},
        "scope_evidence": [{"item_id": a.item_id, "label": a.label, "rationale": a.rationale,
            "evidence": [ev.model_dump(mode="json") for ev in a.evidence if ev.verified]}
            for a in inp.a2_result.assessments if a.item_id in {i.item_id for i in inp.targets()}],
        "targets": [
            {"number": n, "text": item.text, "intent": item.intent,
             "scope_review": {"ai_label": reviews[item.item_id].ai_label,
                 "pm_label": reviews[item.item_id].pm_label,
                 "reason": reviews[item.item_id].reason,
                 "estimate": reviews[item.item_id].estimate} if item.item_id in reviews else None}
            for n, item in enumerate(inp.targets(), 1)
        ],
        "constraints": [
            {"type": item.item_type, "text": item.text} for item in inp.constraints
        ],
        "answers": [{"question_id": a.question_id, "text": a.text} for a in inp.answers],
    }
    if getattr(inp, "request_text", ""):
        payload["request_text"] = inp.request_text
    if version in (EXTENDED_ROLE_PROMPT_VERSION, ACTIVITY_PROMPT_VERSION):
        payload["available_roles"] = sorted(available_roles or [])
    if priced_roles:
        payload["pricing_context"] = {"rate_card_registered": True, "roles_with_rates": sorted(priced_roles),
            "calculated_by": "server", "rule": PRICING_RULE}
    if grade_rates:
        payload["rate_grade_options"] = {role: [row["grade"] for row in rows] for role, rows in grade_rates.items()}
    if uses_wbs_estimation(version):
        payload["wbs_evidence"] = wbs_evidence if wbs_evidence is not None else build_wbs_evidence(
            schedule_context, [item.text for item in inp.targets()])
        if schedule_context:
            data = schedule_context["data"]
            payload["operational_schedule"] = {
                "tasks": [{"name": row["name"]} for row in data.get("tasks", [])],
                "people": [{"name": row["name"], "role": row.get("role"), "grade": row.get("grade")}
                           for row in data.get("people", [])],
            }
    else:
        from app.agents.agent3.effort import available_rule, load_effort_rules
        rules = load_effort_rules()
        payload["test_effort_rules"] = {"version": rules["version"], "note": "검수 전 합성 예시", "rules": {
            key: value for key, value in rules["rules"].items() if available_rule(value, inp)}}
        if schedule_context:
            payload["operational_schedule"] = schedule_context["data"]
    activity = getattr(inp, "work_activity", None)
    if version == ACTIVITY_PROMPT_VERSION:
        payload.update(activity_evidence(activity))
    if activity is not None and not activity.empty:
        payload["work_activity"] = activity.prompt_view()
    return json.dumps(payload, ensure_ascii=False)

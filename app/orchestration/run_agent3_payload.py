"""Versioned Agent 3 persistence DTO, separate from the shared schema v0.3.

No session checkpoint, model scratchpad or internal runtime object is stored here.
"""
from typing import Literal

from pydantic import Field

from app.agents.agent3.contracts import ProvisionalAgent3Output, WorkbookReference
from app.integrations.work_activity.models import WorkActivitySnapshot
from schema.schemas import Agent2Output, _M


class Agent2RunOutput(Agent2Output):
    input_item_hashes: dict[str, str] = Field(default_factory=dict)


class Agent3Source(_M):
    a1_result_id: str
    a2_result_id: str
    answer_ids: list[str] = Field(default_factory=list)
    rate_card_id: str
    quote_links: dict[str, list[str]] = Field(default_factory=dict)
    rate_hash: str
    effort_hash: str
    effort_prompt_version: str | None = None
    policy_hash: str | None = None
    pm_edit_id: str | None = None
    calculation_context_revision: int | None = None
    workbook_source_pinned: bool = False
    workbook_source: WorkbookReference | None = None
    activity_snapshot_hash: str | None = Field(None, description="산정에 쓴 진행 자료 스냅샷 해시")
    pm_judgments: dict[str, str] = Field(default_factory=dict, description="산정에 쓴 PM 확정 범위 판단 (항목 ID → 라벨)")
    conditional_item_ids: list[str] = Field(default_factory=list, description="조건부 산정 대상으로 지정한 확인 항목 ID 목록")


class CustomerDocumentDraft(_M):
    result_id: str = Field(min_length=1)
    impact_result_id: str = Field(min_length=1)
    a2_result_id: str = Field(min_length=1)
    status: Literal["customer_unagreed_draft"] = "customer_unagreed_draft"
    model: str
    subject: str | None = None
    body: str = Field(min_length=1)


class Agent3RunOutput(ProvisionalAgent3Output):
    # /2 = 계산식 v1 pricing·schedule_detail 포함. /1 결과는 읽을 수 있지만 승인 전 재계산이 필요하다.
    contract_version: Literal["agent3-run/1", "agent3-run/2"] = "agent3-run/2"
    documents: dict[Literal["email", "agreement", "scope_reply"], CustomerDocumentDraft] = Field(default_factory=dict)
    source: Agent3Source | None = None
    work_activity: WorkActivitySnapshot | None = Field(None, description="산정에 쓴 진행 자료 (재산정 때 같은 자료를 다시 쓴다)")

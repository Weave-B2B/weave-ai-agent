"""Only fixed, input-free diagnostics may cross the run boundary."""
from app.agents.base import AgentFailure
from app.agents.masking_report import hold
from schema.schemas import AgentError

MESSAGES = {
    "DLP_PROJECT_POLICY": "프로젝트 ID와 Agent 2 승인 목록을 확인하세요.",
    "DLP_DICTIONARY": "프로젝트 사전의 형식과 등록 여부를 확인하세요.",
    "DLP_EMBEDDING_POLICY": "벡터 검색에 필요한 임베딩 보호 설정을 확인하세요.",
    "DLP_BASELINE_SCOPE": "기준선 조회 결과와 프로젝트 소속을 확인하세요.",
    "DLP_DOCUMENT_SCOPE": "기준선 문서 누락 또는 프로젝트 소속 불일치입니다.",
    "DLP_SECTION_SCOPE": "문서 섹션의 프로젝트 소속을 확인하세요.",
    "DLP_NER_TLS": "NER 인증서 로드 또는 TLS 검증 실패입니다. CA와 클라이언트 인증서를 확인하세요.",
    "DLP_NER_TIMEOUT": "NER 요청 시간이 초과됐습니다.",
    "DLP_NER_CONNECTION": "NER 연결에 실패했습니다. 서비스와 네트워크 정책을 확인하세요.",
    "DLP_NER_RESPONSE": "NER 응답 상태 또는 형식 검증에 실패했습니다.",
    "DLP_NER_UNAVAILABLE": "NER 검사 실패입니다. 서비스 상태를 확인하세요.",
    "DLP_INPUT_LIMIT": "검사 대상 필드의 길이 제한을 확인하세요.",
    "DLP_FINANCIAL_REVIEW": "민감한 금융 정보 또는 금융 문서 검토가 필요합니다.",
    "DLP_ACCOUNT_REVIEW": "계좌 식별 정보 검토가 필요합니다.",
    "DLP_PRICE_REVIEW": "안전하게 가릴 수 없는 금액 표기가 있습니다.",
    "DLP_CONTACT_REVIEW": "연락처 또는 식별 정보의 마스킹 결과를 확인하세요.",
    "DLP_CONTENT_POLICY": "입력 보안 규칙에 따라 외부 전송이 보류됐습니다.",
    "DLP_INSPECTION": "전송 전 보호 복사본 검증에 실패했습니다.",
}


class Agent2Hold(AgentFailure):
    def __init__(self, code):
        hold()
        self.diagnostic_code = code if code in MESSAGES else "DLP_INSPECTION"
        super().__init__(AgentError(code="UPSTREAM_NOT_READY", stage="agent2", retryable=False,
                                    message="외부 전송 정책 또는 개인정보 검사 확인이 필요합니다."))


class UnverifiedCitation(Agent2Hold):
    """One unsupported prose citation in an otherwise bound model response."""

    def __init__(self):
        super().__init__("DLP_INSPECTION")


def inspection_error(exc):
    from app.agents.mail_dlp import MailHold
    from app.integrations.mail_ner import NerUnavailable

    if isinstance(exc, NerUnavailable):
        return Agent2Hold(getattr(exc, "reason", "DLP_NER_UNAVAILABLE"))
    if isinstance(exc, MailHold):
        rule = str(exc)
        if rule == "INPUT_LIMIT":
            return Agent2Hold("DLP_INPUT_LIMIT")
        if rule == "ACCOUNT":
            return Agent2Hold("DLP_ACCOUNT_REVIEW")
        if rule == "PRICE_REVIEW":
            return Agent2Hold("DLP_PRICE_REVIEW")
        if rule == "FINANCIAL_REVIEW":
            return Agent2Hold("DLP_FINANCIAL_REVIEW")
        if rule in {"RESIDUAL_REVIEW", "UNSTRUCTURED_CONTACT", "AMBIGUOUS_CONTACT", "CONTEXT_REQUIRED"}:
            return Agent2Hold("DLP_CONTACT_REVIEW")
        return Agent2Hold("DLP_CONTENT_POLICY")
    return Agent2Hold("DLP_INSPECTION")

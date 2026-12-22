from hashlib import sha256
from uuid import UUID
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # 공통 Backend 주소: 모놀리스 또는 Gateway. 서비스별 주소가 비어 있으면 사용한다.
    backend_base_url: str = ""
    backend_project_base_url: str = ""
    backend_change_base_url: str = ""

    @property
    def project_base_url(self) -> str:
        return self.backend_project_base_url.strip() or self.backend_base_url.strip()

    @property
    def change_base_url(self) -> str:
        return self.backend_change_base_url.strip() or self.backend_base_url.strip()

    backend_internal_token: str = ""
    backend_timeout_sec: float = Field(default=10.0, gt=0)
    # Backend가 추가 coordination 계약을 지원할 때만 활성화한다(기존 v2 순차 경로는 유지).
    backend_coordination_enabled: bool = False
    # Loopback prototype only. Explicit local account; no default ADMIN fallback.
    prototype_backend_company_id: str = ""
    prototype_backend_member_id: str = ""
    prototype_backend_member_role: str = ""
    prototype_backend_actor_label: str = "로컬 개발 계정"
    # 색인 결과(A-MQ-02) 전달 경로. 로컬에서 정식 내부 API가 없으면 /dev/document-versions/{document_version_id}/ingest-result
    backend_ingest_result_path: str = "/internal/v1/document-versions/{document_version_id}/ingest-result"
    # 기준선 문서·청크 원문 출처. local: data/kb 샘플 · backend: 백엔드 내부 API(업로드·색인한 실제 문서)
    kb_source: str = "local"
    backend_baseline_chunks_path: str = "/internal/v1/baselines/{baseline_id}/chunks"
    # 범위 분석 결과 전달 (백엔드 ai_analysis). 같은 내부 토큰을 백엔드→AI 분석 요청 확인에도 쓴다
    backend_analysis_result_path: str = "/internal/v1/ai-analyses/{ai_analysis_id}"
    backend_rate_card_path: str = "/internal/v1/rate-cards/{rate_card_id}"
    backend_project_rate_card_path: str = "/internal/v1/projects/{project_id}/rate-card"
    # 계산식 v1 공식 계산기(백엔드). 백엔드 단가표(UUID)로 산정할 때 호출한다.
    backend_calculation_path: str = "/internal/v1/estimates/calculations"
    # 공식 연결이 기본. fixture는 합성 ID의 저장된 예시 응답만 재생한다.
    calculation_mode: Literal["backend", "fixture"] = "backend"
    # true면 계산 정책 미확정·경비 미입력(잠정) 결과의 최종 승인을 막는다. 합성 테스트 흐름은 false.
    calc_require_confirmed_policy: bool = False
    # 총괄 Clarifier: 에이전트 gap을 합쳐 질문·가정으로 정리 (꺼져 있으면 기존 질문 정리 방식)
    supervisor_clarifier_enabled: bool = False
    # Evaluation-gated v2: necessity decisions and the independent policy changes.
    # Both remain opt-in; no deployment/model setting is changed by adding them.
    supervisor_clarification_gate_enabled: bool = False
    clarification_policy_v2_enabled: bool = False
    # Opt-in read-only Project Context Snapshot for Gate input; changes model input, so evaluate as its own version.
    project_context_enabled: bool = False
    # 초안 모드: 대상이 명확한 항목의 세부 조건은 가정하고 진행한다.
    # 대상 식별 질문과 필수 산정 조건은 생략하지 않는다. Clarifier가 켜져 있을 때만 적용된다.
    supervisor_draft_mode: bool = True
    # 작업 진행 자료 조회 (Agent 3 조사 단계): none·fake(합성 데이터)·jira(Jira Cloud 직접 호출)
    work_activity_source: str = "none"
    work_activity_fixture: str = ""
    # 조사 단계가 한 번의 모델 호출에서 고를 조회 수. 1이면 기존 방식(한 번에 하나), 2~3이면 여러 조회를 골라 순서대로 실행
    agent3_probe_batch_size: int = Field(default=1, ge=1, le=3)
    # jira 직접 조회는 서버 공용 토큰을 쓰므로 아래 두 값을 모두 설정해야 한다
    jira_direct_enabled: bool = False
    jira_allowed_weave_project_ids: str = ""   # 조회를 허용할 Weave 프로젝트 ID(쉼표 구분). 비우면 조회하지 않는다
    jira_base_url: str = ""
    jira_site_url: str = ""
    jira_email: str = ""
    jira_api_token: str = ""
    jira_projects: str = ""
    jira_sprint_field: str = "customfield_10020"
    jira_timeout_sec: float = 10.0
    # GitHub 연동 제어 (WORK_ACTIVITY_SOURCE=backend/fake와 함께 동작하며, github_activity_source로 독립 제어도 가능)
    github_activity_source: str = ""   # 비워두면 work_activity_source를 따름. none|fake|backend
    github_enabled: bool = True
    github_timeout_sec: float = 10.0
    # 공수 분석 전용 데이터 품질 임계값(일)
    effort_delay_warn_days: int = 30
    effort_stale_warn_days: int = 60
    prototype_run_db: Path = ROOT / ".prototype-runs" / "runs.sqlite3"

    # fixture: 데이터셋 정답을 에이전트 대신 돌려줌 (오케스트레이션 개발·계약 테스트용)
    # llm: 실제 에이전트 (①②③ 모두 LLM 호출)
    agent_mode: str = "fixture"
    agent2_style: str = "agent"      # agent: LLM이 도구를 골라 쓰는 에이전트 · workflow: 고정 흐름 (비교용)
    agent2_use_hints: bool = True    # ①의 feature_candidates를 검색 없이 후보에 넣을지 (평가 시 힌트 유무 비교)
    agent2_multi_action: bool = True   # 한 응답에 도구 호출 여러 개 (#149: 두 번 평균 정확도 유지·호출 −16%·입력 토큰 −10%). false=한 단계 한 행동
    agent2_read_batch: int = 3       # get_section 한 번에 읽을 수 있는 섹션 수 상한 (1=한 개씩). #144 비교: 3이 토큰·정확도 균형
    # 문서 검토 에이전트 비용 설정 (#148). 26개 사례 비교: 둘 다 켜면 정확도 유지·입력 토큰 −65%·시간 −55%
    doc_review_multi_action: bool = True    # 한 단계에 행동 여러 개 (확인 표시·기록·읽기를 한 번에). false=한 단계 한 행동
    doc_review_read_cap: int = 15           # read_items 한 번에 읽는 항목 상한 (이전 6)
    doc_review_engine: str = "classic"      # classic: 기본 루프 · langgraph: 같은 단계를 LangGraph 노드로 실행 (#249 시범)
    # Langfuse 추적 (#249 시범): 세 값이 모두 있을 때만 켜짐. 기본은 로컬 주소만 허용 (문서 원문이 실린다)
    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_allow_remote: bool = False
    doc_review_llm: str = "native"          # native: 기존 LLM 클라이언트 · langchain: LangChain 채팅 모델 (#249 시범, requirements-langchain.txt 필요)

    # ② 검색 임베딩 (LLM provider와 별개). none이면 어휘 검색만
    embed_provider: str = "none"     # none · fake · openai · gemini · bedrock
    embed_model: str = ""            # 예: text-embedding-3-small · gemini-embedding-001 · amazon.titan-embed-text-v2:0
    embed_api_key: str = ""          # 비우면 LLM_API_KEY 사용 (openai)
    embed_base_url: str = "https://api.openai.com/v1"
    embed_dim: int = Field(default=1024, ge=8)   # Titan v2와 같은 1024로 맞춰 두면 전환 시 차원 변경 없음
    embed_index_path: Path = ROOT / "data" / "index" / "chunk_embeddings.json"
    retrieval_mode: str = "hybrid"   # 임베딩이 켜졌을 때: hybrid(어휘+벡터 RRF) · vector · lexical
    vector_store: str = "local"      # local: embed_index_path JSON · pgvector: vector-db(weave_vector)
    vector_db_url: str = ""          # 예: postgresql://weave:weave@localhost:5433/weave_vector (weave-infra 기본값)
    # 문서 색인 (app.indexing). 로컬은 weave-infra LocalStack (S3_ENDPOINT=http://localhost:4566)
    # PDF 파서. r2: docling + 품질 낮은 페이지 이미지 전사 + 구조 청킹(b1-v3, 기본)
    #           legacy: pdftotext + 섹션 코드 규칙 (원래 합성 템플릿 형식만 읽는다. 되돌릴 때 사용)
    pdf_parser: Literal["r2", "legacy"] = "r2"
    # 품질이 낮은 페이지를 이미지로 전사할 모델. bedrock은 AWS 자격 증명(배포는 Pod 역할), openai는 아래 키
    pdf_r2_transcribe_provider: Literal["bedrock", "openai"] = "bedrock"
    pdf_r2_transcribe_model: str = ""   # 비우면 bedrock: Claude Haiku 4.5(global 프로필), openai: gpt-6-luna
    pdf_r2_openai_api_key: str = ""
    s3_endpoint: str = ""
    s3_access_key_id: str = ""      # 비우면 boto3 기본 자격 증명(환경 변수·~/.aws·IAM 역할). LocalStack은 아무 값(test)
    s3_secret_access_key: str = ""
    s3_region: str = "ap-northeast-2"
    s3_source_bucket: str = "weave-dev-files"
    s3_result_bucket: str = "weave-dev-files"

    # 백엔드 ↔ AI 결과 전달 방식. sqs: 결과 큐로 보낸다. 요청은 워커(python -m app.worker)가 요청 큐에서 받는다
    #   (로컬 .env.example·dev 배포 기본. 큐 URL이 필요해 코드 기본값은 http로 둔다)
    # http: 백엔드 내부 API로 바로 보낸다 (큐 설정 없이 테스트·단독 실행)
    result_transport: Literal["http", "sqs"] = "http"
    sqs_endpoint: str = ""           # 로컬 LocalStack: http://localhost:4566. 배포는 비운다 (Pod IAM 역할)
    sqs_region: str = "ap-northeast-2"
    sqs_index_request_url: str = ""
    sqs_index_result_url: str = ""
    sqs_analysis_request_url: str = ""
    sqs_analysis_result_url: str = ""
    # 워커가 받을 요청 큐 (index·analysis). 나중에 색인·분석 워커를 나눠 배포할 때 하나만 고른다
    worker_queues: str = "index,analysis"
    worker_concurrency: int = Field(default=4, ge=1)          # 전체 처리 상한
    worker_index_concurrency: int = Field(default=1, ge=1)
    worker_analysis_concurrency: int = Field(default=3, ge=1)
    worker_visibility_sec: int = Field(default=120, ge=30)   # 처리하는 동안 이 시간만큼 계속 연장한다
    worker_max_receive_count: int = Field(default=3, ge=1)   # 큐의 DLQ 최대 수신 횟수와 같게 둔다

    data_dir: Path = ROOT / "data"
    rate_card_file: Path | None = None  # Defaults to data/kb/rate_cards.json; replace with a supplied file later.
    eval_dir: Path = ROOT / "eval" / "dataset"

    llm_model: str = ""
    llm_api_key: str = ""
    gemini_api_key: str = ""
    llm_provider: str = "fake"
    llm_max_tokens: int = Field(default=4096, ge=1)
    llm_temperature: float = Field(default=0.0, ge=0, le=2)
    llm_read_timeout_sec: float = Field(default=180, gt=0)
    llm_connect_timeout_sec: float = Field(default=5, gt=0)
    ollama_read_timeout_sec: float = Field(default=300, gt=0)
    ollama_connect_timeout_sec: float = Field(default=10, gt=0)
    ollama_num_predict: int = Field(default=2048, ge=1)
    ollama_keep_alive: str = "30m"
    llm_base_url: str = ""
    ollama_base_url: str = ""
    ollama_model: str = ""
    llm_local_json_mode: str = "prompt"
    llm_fake_responses: str | None = None
    # 역할별 모델 설정 (비우면 llm_model / ollama_model 사용)
    agent1_model: str = ""
    agent2_model: str = ""
    agent3_model: str = ""
    supervisor_model: str = ""
    clarifier_gate_model: str = ""
    clarifier_writer_model: str = ""
    clarifier_search_model: str = ""
    # 수집 메일 의도 분류 (POST /internal/v1/mail-intents). 모델을 비우면 llm_model 사용 (작은 모델 권장)
    mail_intent_model: str = ""
    # Agent1 출력 호환 (#183): true면 기능 확인·견적·알림 항목을 question, 일정·조건 항목 intent를 constraint로 내보낸다.
    # 백엔드(request_item.intent 저장)·화면이 새 item_type·intent를 받게 되면 false로 바꾼다
    agent1_legacy_item_types: bool = True
    # Development pilot only. Without a pilot every enabled scope stays strict.
    dlp_pilot_sha256: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")

    @model_validator(mode="after")
    def validate_pilot(self):
        if self.dlp_pilot_sha256:
            for purpose in ("agent1", "agent2", "agent3", "pdf", "embedding"):
                if getattr(self, f"dlp_{purpose}_enabled"):
                    approved = getattr(self, f"dlp_{purpose}_projects")
                    if sha256(approved.strip().encode()).hexdigest() != self.dlp_pilot_sha256:
                        raise ValueError(f"Missing pilot approval for {purpose}")
        return self

    def protects(self, purpose: str, project: str) -> bool:
        if not getattr(self, f"dlp_{purpose}_enabled"):
            return False
        if not self.dlp_pilot_sha256:
            return True
        try:
            canonical = str(UUID(str(project)))
        except ValueError:
            return True  # Invalid ownership must pass through strict validation.
        if canonical != project:
            return True
        return sha256(canonical.encode()).hexdigest() == self.dlp_pilot_sha256

    dlp_agent1_enabled: bool = False
    dlp_agent1_projects: str = ""
    dlp_agent2_enabled: bool = False
    dlp_agent2_projects: str = ""
    dlp_agent3_enabled: bool = False
    dlp_agent3_projects: str = ""
    dlp_embedding_enabled: bool = False
    dlp_embedding_projects: str = ""
    dlp_pdf_enabled: bool = False
    dlp_pdf_projects: str = ""
    dlp_mail_probe_enabled: bool = False  # Only the exact synthetic mail fixture.
    dlp_mail_projects: str = ""
    dlp_enabled: bool = True
    dlp_private_terms: str = "{}"
    dlp_ner_tls_dir: str = "/run/ner-client"
    mail_intent_max_tokens: int = Field(default=512, ge=1)
    mail_intent_min_confidence: float = Field(default=0.7, ge=0, le=1)  # 미만이면 reviewRequired=true
    mail_intent_max_body_chars: int = Field(default=6000, ge=1)
    aws_region: str = "ap-northeast-2"
    database_url: str = ""  # Postgres 체크포인터·상태 저장 (thread_id = case_id)
    prototype_supervisor_db: Path | None = None  # Optional local SQLite file for Supervisor checkpoints.

    stage_timeout_sec: int = 60       # 단계당 시간 제한 (공통기준 D-6)
    tool_max_retries: int = 2         # retryable 도구 실패 자동 재시도 (공통기준 11장)

        # Prometheus HTTP metrics; explicitly enabled per environment.
    metrics_enabled: bool = False

    # 실행 이벤트 추적 (WEAVE-23)
    event_log_enabled: bool = True
    event_log_sink: Literal["file", "stdout", "none"] = "file"
    event_log_dir: Path = ROOT / "logs" / "runs"
    event_log_include_llm_payload: bool = False
    event_log_llm_payload_max_chars: int = Field(default=0, ge=0)


settings = Settings()

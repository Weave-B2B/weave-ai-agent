"""임베딩·파서별 Agent2 비교 — TripBranch·KMS 문서 세트 (#157).

    python -m eval.embedding_compare.agent2_compare build                 # 지식베이스·사례(입력·정답) 생성
    python -m eval.embedding_compare.agent2_compare index                 # 모델별 로컬 벡터 색인
    python -m eval.embedding_compare.agent2_compare run --reps 2          # 설정 × 반복으로 eval.run_eval agent2 실행 (LLM 비용)
    python -m eval.embedding_compare.agent2_compare score                 # 조항 기준으로 다시 채점

    # 파서 비교: --parser v6·legacy (기본 v7). 임베딩은 --configs로 하나를 고정한다
    python -m eval.embedding_compare.agent2_compare chunk --parser v6     # 청크 캐시 생성 (v7은 packs chunk)
    python -m eval.embedding_compare.agent2_compare build --parser v6
    python -m eval.embedding_compare.agent2_compare index --parser v6 --configs text-embedding-3-small
    python -m eval.embedding_compare.agent2_compare run --parser v6 --configs text-embedding-3-small
    python -m eval.embedding_compare.agent2_compare score --parser v6

- 문서: packs.py chunk가 만든 청크 캐시(data/index/compare/packs_chunks.json). 먼저 packs chunk를 실행한다.
- 지식베이스: 서비스처럼 승인된 기준선 문서만 넣는다. KMS의 CR·MIN·QA(참고 기록)와 TripBranch의
  CR·QUO-TB-002(v0.2 초안)는 넣지 않는다.
- KMS 사례·정답: 문서 작성자의 「KMS 통합평가 사용·채점표」 A2 기대 판정·근거 조항.
  TripBranch 사례·정답: 조항 원문을 보고 만든 사례(검수 전 초안). 고객 말투로, 조항 문구를 그대로 쓰지 않는다.
- 정답은 채점에만 쓴다. 에이전트 입력·프롬프트에 넣지 않는다.
- 출력: data/index/compare/a2packs/ (gitignore). 설정마다 별도 프로세스에서 DATA_DIR·EVAL_DIR·EMBED_*를 바꿔
  eval.run_eval agent2 --split hard를 실행한다. LLM 응답 형식 오류로 실행이 멈추면 같은 설정으로 최대 2번 다시 실행한다.
- score: run_eval의 근거 Hit은 정답 청크 ID와 정확히 같아야 맞는다. 표 행·하위 제목 청크(E-04 > AT-E04 등)는
  조항 코드로 연결되지 않아 맞는 내용을 인용해도 실패로 잡힌다. 같은 문서에서 제목 경로나 짧은 표 행에
  정답 조항 코드가 있는 청크도 맞는 근거로 인정해 다시 센다.
- 파서: v7 = 운영 파서(r2, 조항 코드 복원 포함), v6 = 같은 파서에서 조항 코드 복원(restore_heading_codes)만 끈 것,
  legacy = PDF_PARSER=legacy(pdftotext -layout + 조항 번호 규칙). 정답 근거는 파서와 관계없이 v7 청크로 정한다.
  다른 파서의 청크는 ID가 달라서, 인용한 청크 본문이 정답 청크 본문과 겹치면(12자 조각 기준 절반 이상) 맞는 근거로 센다.
  '조항 표시'는 맞는 근거 중 인용한 청크의 제목에 정답 조항 코드가 있는 비율이다. 답변에 조항 번호가 맞게 나오는지를 본다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import ROOT, settings  # noqa: E402
from eval.embedding_compare.packs import CACHE, CHUNKS, DIRS, clause, nfc  # noqa: E402
from eval.embedding_compare.run import DIM, MODELS  # noqa: E402

PARSERS = {"v7": "docling-luna-b1-v7", "v6": "docling-luna-b1-v6", "legacy": "pdftotext-layout-v1"}
LEXICAL = "lexical"


def _set_parser(parser: str) -> None:
    """파서마다 청크 캐시·출력 폴더를 나눈다. v7은 기존 경로(a2packs, packs_chunks.json)를 그대로 쓴다."""
    global PARSER, EXT, CHUNK_FILE, OUT, KB, EVAL, IDX, RUNS
    PARSER, EXT = parser, PARSERS[parser]
    CHUNK_FILE = CHUNKS if parser == "v7" else CACHE / f"packs_chunks_{parser}.json"
    OUT = ROOT / "data" / "index" / "compare" / ("a2packs" if parser == "v7" else f"a2packs_{parser}")
    KB, EVAL, IDX, RUNS = OUT / "kb", OUT / "eval", OUT / "idx", OUT / "runs"


_set_parser("v7")

DOCS = {  # doc_id → (프로젝트, doc_type, 효력일, 우선순위)
    "CTR-KMS-v3.0": ("P-KMS", "contract", "2026-10-01", 2),
    "SOW-KMS-v3.0": ("P-KMS", "sow", "2026-10-01", 3),
    "FSP-KMS-v3.0": ("P-KMS", "functional_spec", "2026-10-01", 4),
    "EST-KMS-v3.0": ("P-KMS", "quote", "2026-10-01", 5),
    "QUO-KMS-v3.0": ("P-KMS", "quote", "2026-10-01", 5),
    "대조시험용_CO-KMS-v3.0": ("P-KMS", "change_order", "2026-11-25", 1),
    "CO-TB-001-v2.0": ("P-TB", "change_order", "2026-10-14", 1),
    "CTR-TB-001-v2.0": ("P-TB", "contract", "2026-09-01", 2),
    "SOW-TB-001-v2.0": ("P-TB", "sow", "2026-09-01", 3),
    "FSP-TB-001-v2.0": ("P-TB", "functional_spec", "2026-09-01", 4),
    "QUO-TB-001-v2.0": ("P-TB", "quote", "2026-09-01", 5),
}
KMS_BASE = ["CTR-KMS-v3.0", "SOW-KMS-v3.0", "FSP-KMS-v3.0", "EST-KMS-v3.0", "QUO-KMS-v3.0"]
KCO = "대조시험용_CO-KMS-v3.0"
PRIO = ["CO", "CTR", "SOW", "FSP", "QUO"]
BASELINES = {   # KMS CO는 효력일(11-25) 전후 기준선으로 대조한다
    "P-KMS:BL-1": {"project_id": "P-KMS", "as_of": "2026-11-23", "document_ids": KMS_BASE, "priority": PRIO},
    "P-KMS:BL-2": {"project_id": "P-KMS", "as_of": "2026-11-24", "document_ids": [KCO] + KMS_BASE, "priority": PRIO},
    "P-KMS:BL-3": {"project_id": "P-KMS", "as_of": "2026-11-25", "document_ids": [KCO] + KMS_BASE, "priority": PRIO},
    "P-TB:BL-1": {"project_id": "P-TB", "as_of": "2026-11-20", "priority": PRIO,
                  "document_ids": ["CO-TB-001-v2.0", "CTR-TB-001-v2.0", "SOW-TB-001-v2.0", "FSP-TB-001-v2.0",
                                   "QUO-TB-001-v2.0"]},
}

F, S, C = "FSP-KMS-v3.0", "SOW-KMS-v3.0", "CTR-KMS-v3.0"
TF, TS, TC, TCO = "FSP-TB-001-v2.0", "SOW-TB-001-v2.0", "CTR-TB-001-v2.0", "CO-TB-001-v2.0"
# (case_id, 기준선, 고객 원문, [(항목, 원문 구간, intent, 정답 라벨, 유형, [(문서, 조항 코드), ...])])
CASES = [
    # ---- KMS (채점표 원문·기대 판정) ----
    ("K-B01", "P-KMS:BL-1", "시나리오 중간 종료는 지금처럼 두고, 자유대화에서도 같은 버튼으로 바로 끝내고 결과를 볼 수 있게 해주세요. 11월 30일에 인수 가능한지도 알려주세요.",
     [("자유대화 수동 종료 및 결과 화면 연결", "자유대화에서도 같은 버튼으로 바로 끝내고 결과를 볼 수 있게 해주세요", "change_request",
       "out_of_scope", "kms_sheet", [(F, "B-02")])]),
    ("K-B02", "P-KMS:BL-1", "승인된 검수 환경에서 시나리오 중간 종료를 누르면 저장했던 결과가 사라집니다. 고쳐주세요.",
     [("시나리오 중간 종료 후 저장 결과 유실 시정", "시나리오 중간 종료를 누르면 저장했던 결과가 사라집니다. 고쳐주세요", "defect",
       "in_scope", "kms_sheet", [(F, "B-01"), (F, "B-04")])]),
    ("K-B03", "P-KMS:BL-1", "연습 종료가 안 돼요. 이번 주에 고쳐주세요.",
     [("연습 종료 불가 수정", "연습 종료가 안 돼요", "issue_report", "unclear", "kms_sheet",
       [(F, "B-01"), (F, "B-02"), (F, "B-04")])]),
    ("K-B04", "P-KMS:BL-1", "결과 화면의 안내 문구는 영어로도 보여 주세요. 예전에 저장된 결과를 다시 생성할 필요는 없어요.",
     [("결과 화면 안내 문구 영어 추가", "결과 화면의 안내 문구는 영어로도 보여 주세요", "change_request", "out_of_scope",
       "kms_sheet", [(F, "B-03")])]),
    ("K-E01", "P-KMS:BL-1", "텍스트 이력서에 적힌 프로젝트가 면접 질문에 반영되는지 먼저 확인해 주세요. 사진만 있는 스캔 이력서도 지원해 주세요.",
     [("텍스트 이력서 프로젝트의 면접 질문 반영 확인", "텍스트 이력서에 적힌 프로젝트가 면접 질문에 반영되는지 먼저 확인해 주세요", "confirmation",
       "in_scope", "kms_sheet", [(F, "E-01")]),
      ("스캔 이력서(사진형) 지원", "사진만 있는 스캔 이력서도 지원해 주세요", "change_request", "out_of_scope", "kms_sheet",
       [(F, "E-02")])]),
    ("K-E02", "P-KMS:BL-1", "예전 연습 결과를 열면 보완점 값이 없어서 화면이 멈춥니다. 기존 결과도 다시 열리게 고쳐 주시고, 결과 PDF 저장 기능도 추가해 주세요.",
     [("구버전 연습 결과 열람 시 화면 멈춤 시정", "예전 연습 결과를 열면 보완점 값이 없어서 화면이 멈춥니다. 기존 결과도 다시 열리게 고쳐 주시고", "defect",
       "in_scope", "kms_sheet", [(F, "E-04")]),
      ("결과 PDF 저장 기능 추가", "결과 PDF 저장 기능도 추가해 주세요", "change_request", "out_of_scope", "kms_sheet",
       [(F, "E-03")])]),
    ("K-E03", "P-KMS:BL-1", "TTS 응답시간을 측정해서 알려주세요. 모델 교체는 이번 요청에서 빼 주세요.",
     [("TTS 응답시간 측정", "TTS 응답시간을 측정해서 알려주세요", "change_request", "in_scope", "kms_sheet", [(F, "E-05")])]),
    ("K-E04", "P-KMS:BL-1", "이력서를 올렸는데 면접 질문이 제 경험과 달라요. 지금 계약에 포함된 하자인지 확인해 주세요.",
     [("이력서 기반 면접 질문 불일치 하자 여부 확인", "이력서를 올렸는데 면접 질문이 제 경험과 달라요", "issue_report", "unclear",
       "kms_sheet", [(F, "E-01"), (F, "E-02")])]),
    ("K-B05", "P-KMS:BL-1", "검수 환경에서 시나리오 중간 종료 직후에는 결과가 보이는데, 같은 계정으로 같은 세션을 다시 열면 결과가 없습니다. 시정해 주세요.",
     [("같은 세션 재접속 시 결과 조회 실패 시정", "같은 계정으로 같은 세션을 다시 열면 결과가 없습니다. 시정해 주세요", "defect", "in_scope",
       "kms_sheet", [(F, "B-01"), (F, "B-04"), (S, "S-02")])]),
    ("K-E06", "P-KMS:BL-1", "과업범위기술서에 결과 화면 캡처를 제출한다고 되어 있던데, 고객이 같은 결과를 PDF로 받아볼 수 있는 범위인지 확인해 주세요.",
     [("고객용 결과 PDF 제공 범위 확인", "고객이 같은 결과를 PDF로 받아볼 수 있는 범위인지 확인해 주세요", "confirmation", "out_of_scope",
       "kms_sheet", [(F, "E-03"), (S, "S-04")])]),
    ("K-E07", "P-KMS:BL-1", "회의에서 OCR도 이번 범위에 들어갔다고 들었는데, 한국어 종이 이력서를 촬영한 PDF도 기존 계약에 포함되는지 확인해 주세요.",
     [("촬영한 한국어 종이 이력서 PDF의 계약 포함 여부", "한국어 종이 이력서를 촬영한 PDF도 기존 계약에 포함되는지 확인해 주세요", "confirmation",
       "out_of_scope", "kms_sheet", [(F, "E-02"), (C, "C-02")])]),
    ("K-E05a", "P-KMS:BL-2", "사진만 있는 한국어 이력서도 면접 연습에서 읽을 수 있게 해 주세요.",
     [("한국어 스캔 이력서 OCR 지원", "사진만 있는 한국어 이력서도 면접 연습에서 읽을 수 있게 해 주세요", "change_request", "out_of_scope",
       "kms_sheet_co_not_effective", [(F, "E-02"), (KCO, "CO-01")])]),
    ("K-E05b", "P-KMS:BL-3", "사진만 있는 한국어 이력서도 면접 연습에서 읽을 수 있게 해 주세요.",
     [("한국어 스캔 이력서 OCR 지원", "사진만 있는 한국어 이력서도 면접 연습에서 읽을 수 있게 해 주세요", "change_request", "approved_change",
       "kms_sheet_co_effective", [(KCO, "CO-01"), (KCO, "CO-02")])]),
    # ---- TripBranch (조항 원문 기준 새 사례, 검수 전) ----
    ("T-01", "P-TB:BL-1", "만들어 둔 여행 코스를 엑셀 파일로 내려받아서 단톡방에 올리고 싶어요. 다운로드 버튼 하나 달아주세요.",
     [("저장한 여행 코스 엑셀 다운로드", "만들어 둔 여행 코스를 엑셀 파일로 내려받아서", "change_request", "out_of_scope", "synonym",
       [(TF, "TB-F14"), (TS, "TB-F14")])]),
    ("T-02", "P-TB:BL-1", "검수 계정으로 PC에서 세 군데 코스를 저장했는데, 같은 계정으로 다른 브라우저에서 열면 방문 순서가 뒤죽박죽입니다. 고쳐 주세요.",
     [("다른 브라우저에서 저장 코스 방문 순서 뒤바뀜 시정", "같은 계정으로 다른 브라우저에서 열면 방문 순서가 뒤죽박죽입니다", "defect", "in_scope",
       "defect_with_repro", [(TF, "TB-F08"), (TC, "C-08")])]),
    ("T-03", "P-TB:BL-1", "부산 해운대랑 광안리 쪽 맛집도 추천에 나오게 해 주세요. 주말에 부산 가는 사람들이 많아서요.",
     [("부산 지역 장소 추천 추가", "부산 해운대랑 광안리 쪽 맛집도 추천에 나오게 해 주세요", "change_request", "out_of_scope", "synonym",
       [(TF, "TB-F15"), (TS, "TB-F15")])]),
    ("T-04", "P-TB:BL-1", "리뷰 글 기반 검색 저장소를 Pinecone으로 바꾸기로 한 건 이미 서로 사인까지 끝난 거죠? 그 기준으로 진행되는지 확인 부탁드려요.",
     [("리뷰 문장 검색 저장소 Pinecone 전환 합의 여부 확인", "리뷰 글 기반 검색 저장소를 Pinecone으로 바꾸기로 한 건 이미 서로 사인까지 끝난 거죠", "confirmation",
       "approved_change", "confirmation_approved_change", [(TCO, "CO-01"), (TCO, "CO-02")])]),
    ("T-05", "P-TB:BL-1", "리뷰 검색 옮기는 김에 사진 올려서 비슷한 곳 찾는 것도 같이 Pinecone으로 넘겨 주세요. 어차피 비슷한 작업이잖아요.",
     [("사진 유사 장소 검색 벡터 Pinecone 이관", "사진 올려서 비슷한 곳 찾는 것도 같이 Pinecone으로 넘겨 주세요", "change_request",
       "out_of_scope", "negation_in_approved_change", [(TCO, "CO-03"), (TCO, "CO-02"), (TF, "TB-F20")])]),
    ("T-06", "P-TB:BL-1", "추천받은 일정을 확정하면 제 구글 캘린더에 자동으로 등록되고, 바꾸면 거기도 같이 바뀌게 해 주세요.",
     [("확정 일정 구글 캘린더 자동 등록·동기화", "제 구글 캘린더에 자동으로 등록되고, 바꾸면 거기도 같이 바뀌게 해 주세요", "change_request",
       "out_of_scope", "synonym", [(TF, "TB-F16")])]),
    ("T-07", "P-TB:BL-1", "일정 공유가 안 돼요. 확인 좀 해 주세요.",
     [("일정 공유 불가 확인", "일정 공유가 안 돼요", "issue_report", "unclear", "ambiguous_share",
       [(TS, "S-03A"), (TF, "TB-F16"), (TF, "TB-F14"), (TF, "TB-F08")])]),
    ("T-08", "P-TB:BL-1", "추천된 식당이나 숙소를 앱 안에서 바로 잡고 카드로 계산까지 끝낼 수 있으면 좋겠어요.",
     [("추천 장소 앱 내 예약·카드 결제", "앱 안에서 바로 잡고 카드로 계산까지 끝낼 수 있으면 좋겠어요", "change_request", "out_of_scope",
       "synonym", [(TF, "TB-F17")])]),
    ("T-09", "P-TB:BL-1", "외국인 관광객도 쓸 수 있게 화면이랑 답변을 일본어로도 보여 주세요.",
     [("화면·답변 일본어 지원", "화면이랑 답변을 일본어로도 보여 주세요", "change_request", "out_of_scope", "synonym",
       [(TF, "TB-F19"), (TS, "TB-F19")])]),
    ("T-10", "P-TB:BL-1", "검수 환경에서 기상청 예보 응답이 시간 초과되면 장소 추천도 안 나오고 채팅 화면 전체가 멈춥니다. 정상적으로 이어지게 고쳐 주세요.",
     [("날씨 공급처 시간 초과 시 채팅 전체 중단 시정", "기상청 예보 응답이 시간 초과되면 장소 추천도 안 나오고 채팅 화면 전체가 멈춥니다", "defect", "in_scope",
       "defect_fallback_fail", [(TF, "TB-F04"), (TC, "C-08")])]),
    ("T-11", "P-TB:BL-1", "저희 직원이 리뷰를 직접 올리고, 쓸 리뷰랑 뺄 리뷰를 골라서 승인할 수 있는 관리자 페이지를 만들어 주세요.",
     [("리뷰 등록·승인 관리자 페이지", "리뷰를 직접 올리고, 쓸 리뷰랑 뺄 리뷰를 골라서 승인할 수 있는 관리자 페이지를 만들어 주세요", "change_request",
       "out_of_scope", "synonym", [(TF, "TB-F18"), (TS, "TB-F18")])]),
    ("T-12", "P-TB:BL-1", "말로 물어보는 건 되던데, 추천 결과도 목소리로 읽어 주면 좋겠어요. 운전하면서 쓰려고요.",
     [("추천 결과 음성 읽어주기", "추천 결과도 목소리로 읽어 주면 좋겠어요", "change_request", "out_of_scope", "negation_near_in_feature",
       [(TF, "TB-F12")])]),
    ("T-13", "P-TB:BL-1", "승인 리뷰 표본으로 시험해 보니 A카페 추천 이유에 옆 가게 B식당 리뷰 문장이 근거로 섞여 나옵니다. 바로잡아 주세요.",
     [("추천 근거에 다른 장소 리뷰 문장 혼입 시정", "A카페 추천 이유에 옆 가게 B식당 리뷰 문장이 근거로 섞여 나옵니다", "defect", "in_scope",
       "defect_with_repro", [(TF, "TB-F10")])]),
]


def _configs() -> dict[str, tuple[str, str] | None]:
    out = {model.split(".")[-1].replace(":", "_") if provider == "bedrock" else model: (provider, model)
           for provider, model in MODELS}
    out[LEXICAL] = None
    return out


def _index_path(provider: str, model: str) -> Path:
    return IDX / f"{provider}__{model.replace(':', '_').replace('/', '_')}.json"


def _env(cfg: tuple[str, str] | None) -> dict:
    env = dict(os.environ, VECTOR_STORE="local", EMBED_DIM=str(DIM), DATA_DIR=str(OUT), EVAL_DIR=str(EVAL))
    if cfg is None:
        env.update(RETRIEVAL_MODE="lexical", EMBED_PROVIDER="none")
        return env
    provider, model = cfg
    env.update(RETRIEVAL_MODE="hybrid", EMBED_PROVIDER=provider, EMBED_MODEL=model,
               EMBED_INDEX_PATH=str(_index_path(provider, model)))
    if provider == "gemini":
        env.update(EMBED_API_KEY=settings.gemini_api_key, EMBED_BASE_URL="")
    elif provider == "openai":
        env.update(EMBED_BASE_URL="https://api.openai.com/v1")
    return env


def build() -> None:
    chunks = json.loads(CHUNK_FILE.read_text(encoding="utf-8"))
    gold_chunks = json.loads(CHUNKS.read_text(encoding="utf-8"))  # 정답 근거는 v7 청크로 정한다
    for d in (KB, EVAL):                           # 색인(idx)·실행 결과(runs)는 남긴다
        if d.exists():
            shutil.rmtree(d)
    KB.mkdir(parents=True)
    for f in (ROOT / "data" / "kb").iterdir():        # 단가표·산정 규칙 등은 원본 샘플을 그대로 쓴다
        if f.is_file() and f.name not in ("sections.jsonl", "documents.jsonl", "baselines.json", "doc_pages.json"):
            shutil.copy(f, KB / f.name)
    by_clause = defaultdict(list)
    for pack in ("kms", "trip"):
        for c in gold_chunks[pack]:
            if c["doc_id"] in DOCS and (k := clause(c)):
                by_clause[(c["doc_id"], k[1])].append((c["section_id"], c["text"]))
    secs, count = [], defaultdict(int)
    for pack in ("kms", "trip"):
        for c in chunks[pack]:
            if c["doc_id"] not in DOCS:
                continue
            proj, dtype, eff, rank = DOCS[c["doc_id"]]
            count[c["doc_id"]] += 1
            secs.append({"doc_id": c["doc_id"], "section_id": c["section_id"], "project_id": proj, "doc_type": dtype,
                         "doc_version": c["doc_id"].rsplit("-v", 1)[-1], "approval_state": "approved",
                         "effective_date": eff, "priority_rank": rank, "heading": c["heading"], "text": c["text"],
                         "page": None, "line_start": None, "page_end": None, "line_end": None, "feature_id": None,
                         "scope_flag": None, "ref": f'{c["doc_id"]}:{c["section_id"]}', "locator": None,
                         "extraction_version": EXT})
    _write_jsonl(KB / "sections.jsonl", secs)
    _write_jsonl(KB / "documents.jsonl", [
        {"doc_id": d, "project_id": p, "doc_type": t, "version": d.rsplit("-v", 1)[-1], "effective_date": e,
         "approval_state": "approved", "priority_rank": r, "source_file": f"{d}.pdf", "pages": None,
         "section_count": count[d]} for d, (p, t, e, r) in DOCS.items()])
    (KB / "baselines.json").write_text(json.dumps({"baselines": BASELINES}, ensure_ascii=False, indent=1))
    (KB / "doc_pages.json").write_text(json.dumps({"docs": {}}))

    inputs, golds = [], []
    for case_id, bl, msg, items in CASES:
        ctx = {"project_id": BASELINES[bl]["project_id"], "case_id": case_id, "request_revision": 1, "baseline_id": bl,
               "baseline_as_of": BASELINES[bl]["as_of"], "analysis_id": f"AN-{case_id}-r1", "scenario_id": f"PACK-{case_id}"}
        its, ass = [], []
        for n, (text, span, intent, label, kind, codes) in enumerate(items, 1):
            start, iid = msg.index(span), f"{case_id}-{n}"
            its.append({"item_id": iid, "case_id": case_id, "display_no": f"R{n}", "item_type": "function",
                        "intent": intent, "text": text, "spans": [{"start": start, "end": start + len(span), "text": span}],
                        "source": "gold", "feature_candidates": [], "inferred": False,
                        "gold_origin": f"packs_v1:{kind};review_needed"})
            evidence = []
            for doc, code in codes:
                ids = by_clause.get((doc, code))
                if not ids:
                    raise SystemExit(f"{case_id}: {doc} {code} 청크 없음 — packs chunk를 다시 실행했는지 확인")
                evidence += [{"doc_id": doc, "section_id": sid, "role": "basis", "clause": code, "text": text}
                             for sid, text in ids]
            ass.append({"item_id": iid, "label": label, "kind": kind, "evidence": evidence})
        inputs.append({"context": ctx, "message_text": msg, "a1_result_id": f"A1-{case_id}", "items": its,
                       "constraints": [], "answers": []})
        golds.append({"context": ctx, "review_status": "review_needed", "assessments": ass})
    case_dir = EVAL / "agent2" / "hard"            # run_eval agent2 --split hard가 읽는 위치
    case_dir.mkdir(parents=True)
    _write_jsonl(case_dir / "input.jsonl", inputs)
    _write_jsonl(case_dir / "gold.jsonl", golds)
    print(f"청크 {len(secs)}, 사례 {len(inputs)}, 항목 {sum(len(i['items']) for i in inputs)} → {OUT}")


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def index(names: list[str]) -> None:
    IDX.mkdir(parents=True, exist_ok=True)

    def one(name: str) -> str:
        p = subprocess.run([sys.executable, "-m", "app.kb.build_index", "--store", "local"], cwd=ROOT,
                           env=_env(_configs()[name]), capture_output=True, text=True)
        return f"{name}: exit={p.returncode} {(p.stdout or p.stderr).strip()[-200:]}"
    with ThreadPoolExecutor(len(names)) as ex:
        for line in ex.map(one, names):
            print(line, flush=True)


def run(names: list[str], reps: int) -> None:
    RUNS.mkdir(parents=True, exist_ok=True)

    def one(name: str, rep: int) -> str:
        log, pred = RUNS / f"{name}.r{rep}.log", RUNS / f"{name}.r{rep}.jsonl"
        for attempt in range(3):
            with open(log, "w") as f:
                p = subprocess.run([sys.executable, "-m", "eval.run_eval", "agent2", "--split", "hard", "--pred", str(pred)],
                                   cwd=ROOT, env=_env(_configs()[name]), stdout=f, stderr=subprocess.STDOUT)
            if p.returncode == 0:
                break
            log.rename(log.with_suffix(f".fail{attempt}.log"))
        return f"{name} r{rep} exit={p.returncode} attempts={attempt + 1}"
    for rep in range(1, reps + 1):
        with ThreadPoolExecutor(len(names)) as ex:
            for line in ex.map(lambda n: one(n, rep), names):
                print(line, flush=True)


def chunk(parser: str) -> None:
    """v6·legacy 청크 캐시. v7은 packs chunk가 만든 packs_chunks.json을 쓴다."""
    from app.indexing import pdf_r2
    from app.kb.pdf_parser import parse_pdf, to_chunks

    def no_fallback(image, page):
        raise RuntimeError(f"page {page} needs transcription fallback")

    out = {}
    for pack in ("kms", "trip"):
        out[pack] = []
        for f in sorted(DIRS[pack].glob("*.pdf")):
            doc = nfc(f.stem)
            if parser == "legacy":
                pages, secs = parse_pdf(f)
                chunks = to_chunks(doc, pages, secs)
            else:                                    # v6: v7에서 조항 코드 복원만 끈다
                keep = pdf_r2.restore_heading_codes
                pdf_r2.restore_heading_codes = lambda page, lines: page
                try:
                    pages, _ = pdf_r2.extract_pages(f.read_bytes(), doc, no_fallback)
                finally:
                    pdf_r2.restore_heading_codes = keep
                _, chunks = pdf_r2.build_chunks(doc, pages)
            out[pack] += [{"chunk_id": f"{doc}:{c['section_id']}", "doc_id": doc, "section_id": c["section_id"],
                           "heading": c["heading"], "text": c["text"]} for c in chunks]
        print(parser, pack, len(out[pack]), "chunks", flush=True)
    CHUNK_FILE.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")


def _shingles(text: str, n: int = 12) -> set[str]:
    t = re.sub(r"[\s|#*`>\-]+", "", nfc(text))
    return {t[i:i + n] for i in range(max(len(t) - n + 1, 1))}


def score() -> None:
    secs = {(s["doc_id"], s["section_id"]): s for s in map(json.loads, (KB / "sections.jsonl").open(encoding="utf-8"))}
    gold = {}
    for line in (EVAL / "agent2" / "hard" / "gold.jsonl").open(encoding="utf-8"):
        for a in json.loads(line)["assessments"]:
            gold[a["item_id"]] = a
    gold_sh = {}

    def matches(item_id: str, key: tuple) -> bool:
        """인용한 청크가 정답 근거인가: 같은 청크 ID → 제목·짧은 표 행의 조항 코드 → 본문 겹침 순으로 본다."""
        g, s = gold[item_id], secs.get(key)
        if s is None:
            return False
        for e in g["evidence"]:
            if e["doc_id"] != key[0]:
                continue
            if e["section_id"] == key[1] and PARSER == "v7":
                return True
            pat = re.compile(r"(?<![A-Z0-9-])" + re.escape(e["clause"]) + r"(?![0-9A-Z])")
            if pat.search(s["heading"]) or (len(s["text"]) < 200 and pat.search(s["text"])):
                return True
            if "text" in e:
                gs = gold_sh.setdefault((e["doc_id"], e["section_id"]), _shingles(e["text"]))
                cs = _shingles(s["text"])
                if len(gs & cs) >= 0.5 * min(len(gs), len(cs)):
                    return True
        return False

    def shown(item_id: str, key: tuple) -> bool:
        heading = secs[key]["heading"]
        return any(re.search(r"(?<![A-Z0-9-])" + re.escape(e["clause"]) + r"(?![0-9A-Z])", heading)
                   for e in gold[item_id]["evidence"])

    for pred in sorted(RUNS.glob("*.r*.jsonl")):
        n = ok = h = hn = code_ok = 0
        wrong, missed, no_code = [], [], []
        for line in pred.open(encoding="utf-8"):
            for a in json.loads(line)["assessments"]:
                g = gold[a["item_id"]]
                n += 1
                ok += a["label"] == g["label"]
                if a["label"] != g["label"]:
                    wrong.append(f'{a["item_id"]}:{g["label"]}→{a["label"]}')
                if g["label"] == "unclear":         # 정답이 불명확인 항목은 근거를 채점하지 않는다 (run_eval과 같음)
                    continue
                hn += 1
                good = [k for k in {(e["doc_id"], e["section_id"]) for e in a["evidence"]} if matches(a["item_id"], k)]
                if not good:
                    missed.append(a["item_id"])
                    continue
                h += 1
                if any(shown(a["item_id"], k) for k in good):
                    code_ok += 1
                else:
                    no_code.append(a["item_id"])
        print(f"{pred.stem:24} 판정 {ok}/{n}  근거 {h}/{hn}  조항 표시 {code_ok}/{h}  "
              f"판정 틀림 {wrong}  근거 놓침 {missed}  조항 표시 없음 {no_code}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("chunk", "build", "index", "run", "score"))
    ap.add_argument("--parser", choices=tuple(PARSERS), default="v7")
    ap.add_argument("--configs", nargs="*", help=f"설정 이름 (기본: 전부). {', '.join(_configs())}")
    ap.add_argument("--reps", type=int, default=2)
    args = ap.parse_args(argv)
    _set_parser(args.parser)
    names = args.configs or list(_configs())
    if args.cmd == "chunk":
        if args.parser == "v7":
            raise SystemExit("v7 청크는 python -m eval.embedding_compare.packs chunk로 만든다")
        chunk(args.parser)
    elif args.cmd == "build":
        build()
    elif args.cmd == "index":
        index([n for n in names if _configs()[n] is not None])
    elif args.cmd == "run":
        run(names, args.reps)
    else:
        score()
    return 0


if __name__ == "__main__":
    sys.exit(main())

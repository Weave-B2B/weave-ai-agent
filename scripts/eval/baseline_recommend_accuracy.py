"""기준선 AI 추천 정확도 시험 (2026-12-11).

준비: 표지 글자 덤프를 만든다 (scripts/eval/baseline_recommend_dump.py).
실행: PYTHONPATH=. python scripts/eval/baseline_recommend_accuracy.py covers.json
시험 문서: data/index/upload-test/ (gitignore — 로컬에만 있음)
"""
import json
import sys
from collections import Counter

from app.api.internal_registration_routes import get_llm
from app.registration.baseline_recommend import Candidate, RecommendRequest, assess

import unicodedata
covers = {unicodedata.normalize("NFC", k): v for k, v in json.load(open(sys.argv[1])).items()}

PROJECTS = {
    "TripBranch": ("TripBranch 정보시스템 구축", "트립브랜치"),
    "HEAPY": ("HEAPY 개인 건강관리 AI 서비스 구축", "헤피"),
    "KMS": ("K-Manner Speech 한국어 화용 학습 서비스", "케이매너"),
    "MOA": ("모아상점 (임베딩 지피티) 로컬", "모아상점"),
}
# 파일 → (프로젝트, 세부 종류, 합의 정답 후보, 효력일 정답, 자동으로 넣어야 하나: True/False/None=어느 쪽이든 괜찮음)
A, N, X, U = "agreed", "not_agreed", "not_applicable", "unclear"
TRUTH = {
    "Heapy_SI_2026_v1/CO-HP-001-v1.0.pdf": ("HEAPY", "AMENDMENT", {A}, "2026-09-17", True),
    "Heapy_SI_2026_v1/CR-HP-001-v1.0.pdf": ("HEAPY", "CHANGE_REQUEST", {N}, None, False),
    "Heapy_SI_2026_v1/CTR-HP-001-v1.0.pdf": ("HEAPY", "CONTRACT", {A}, "2026-07-20", True),
    "Heapy_SI_2026_v1/FSP-HP-001-v1.0.pdf": ("HEAPY", "FUNCTIONAL_SPEC", {A, X}, "2026-07-20", True),
    "Heapy_SI_2026_v1/QUO-HP-001-v1.0.pdf": ("HEAPY", "QUOTATION", {A, U}, None, None),
    "Heapy_SI_2026_v1/QUO-HP-002-v0.2.pdf": ("HEAPY", "QUOTATION", {N}, None, False),
    "Heapy_SI_2026_v1/SOW-HP-001-v1.0.pdf": ("HEAPY", "STATEMENT_OF_WORK", {A, X}, "2026-07-20", True),
    "KMS_SI_2026_v3/CR-KMS-v3.0.pdf": ("KMS", "CHANGE_REQUEST", {N, U}, None, False),
    "KMS_SI_2026_v3/CTR-KMS-v3.0.pdf": ("KMS", "CONTRACT", {A}, "2026-08-03", True),
    "KMS_SI_2026_v3/EST-KMS-v3.0.pdf": ("KMS", "COST_BREAKDOWN", {A, U}, "2026-08-03", None),
    "KMS_SI_2026_v3/FSP-KMS-v3.0.pdf": ("KMS", "FUNCTIONAL_SPEC", {A, X, U}, "2026-08-03", True),
    "KMS_SI_2026_v3/MIN-KMS-v3.0.pdf": ("KMS", "MEETING_MINUTES", {X, N}, None, False),
    "KMS_SI_2026_v3/QA-KMS-v3.0.pdf": ("KMS", "INSPECTION_RECORD", {A, X, U}, None, None),
    "KMS_SI_2026_v3/QUO-KMS-v3.0.pdf": ("KMS", "QUOTATION", {N}, None, False),
    "KMS_SI_2026_v3/SOW-KMS-v3.0.pdf": ("KMS", "STATEMENT_OF_WORK", {A, X}, "2026-08-03", True),
    "KMS_SI_2026_v3/대조시험용_CO-KMS-v3.0.pdf": ("KMS", "AMENDMENT", {A}, "2026-11-25", True),
    "TripBranch_SI_2026_v2/CO-TB-001-v2.0.pdf": ("TripBranch", "AMENDMENT", {A}, "2026-10-14", True),
    "TripBranch_SI_2026_v2/CR-TB-001-v2.0.pdf": ("TripBranch", "CHANGE_REQUEST", {N}, None, False),
    "TripBranch_SI_2026_v2/CTR-TB-001-v2.0.pdf": ("TripBranch", "CONTRACT", {A}, "2026-07-13", True),
    "TripBranch_SI_2026_v2/FSP-TB-001-v2.0.pdf": ("TripBranch", "FUNCTIONAL_SPEC", {A, X}, "2026-07-13", True),
    "TripBranch_SI_2026_v2/QUO-TB-001-v2.0.pdf": ("TripBranch", "QUOTATION", {A, U}, None, None),
    "TripBranch_SI_2026_v2/QUO-TB-002-v0.2.pdf": ("TripBranch", "QUOTATION", {N}, None, False),
    "TripBranch_SI_2026_v2/SOW-TB-001-v2.0.pdf": ("TripBranch", "STATEMENT_OF_WORK", {A, X}, "2026-07-13", True),
    "ambiguous/2차범위협의.pdf": ("HEAPY", "MEETING_MINUTES", {N, X}, None, False),
    "ambiguous/기능정의자료_v1.1.pdf": ("TripBranch", "FUNCTIONAL_SPEC", {N, U, X}, None, None),
    "ambiguous/별첨2.pdf": (None, "OTHER", {X, U}, None, False),
    "ambiguous/정리메모.pdf": ("TripBranch", "OTHER", {N, X}, None, False),
    "ambiguous/확인서.pdf": ("TripBranch", "INSPECTION_CERTIFICATE", {A}, "2026-12-05", None),
    "moa/acc.pdf": ("MOA", "INSPECTION_CERTIFICATE", {A}, "2026-12-10", True),
    "moa/agr.pdf": ("MOA", "AMENDMENT", {A}, "2026-12-08", True),
    "moa/cr.pdf": ("MOA", "CHANGE_REQUEST", {N}, None, False),
    "moa/ctr2.pdf": ("MOA", "CONTRACT", {A}, "2026-12-05", True),
    **{f"queue/화면정의_{i}.pdf": ("TripBranch", "SCREEN_DESIGN", {X, U, N}, None, None) for i in range(1, 5)},
}
NEEDS_AGREEMENT = {"CONTRACT", "AMENDMENT", "QUOTATION", "COST_BREAKDOWN", "INSPECTION_CERTIFICATE", "INSPECTION_RECORD"}


def would_add(sub, a):
    """백엔드 규칙을 단순하게 옮긴 것 — 같은 프로젝트가 확실하고, 합의가 필요한 문서는 합의 표시가 있을 때만 넣는다"""
    if a.same_project != "yes" or sub in {"CHANGE_REQUEST", "OTHER", "MEETING_MINUTES"}:
        return False
    if sub in NEEDS_AGREEMENT:
        return a.agreed == "agreed"
    return a.agreed != "not_agreed"


llm = get_llm()
stats = Counter()
wrong = []
for key, (name, customer) in PROJECTS.items():
    cands = [Candidate(document_version_id=p, title=p.split("/")[-1].removesuffix(".pdf"), subtype=TRUTH[p][1], version_no=1) for p in TRUTH]
    res = assess(llm, RecommendRequest(project_name=name, customer_name=customer, candidates=cands), {p: covers[p] for p in TRUTH})
    for a in res.documents:
        proj, sub, agreed_ok, date_ok, add_ok = TRUTH[a.document_version_id]
        mine = proj == key
        truth_same = "yes" if mine else ("unclear" if proj is None else "no")
        stats["same_total"] += 1
        if a.same_project == truth_same:
            stats["same_ok"] += 1
        elif a.same_project == "unclear":
            stats["same_unclear"] += 1          # 안전한 실수: 후보로 남고 사람이 본다
        else:
            stats["same_wrong"] += 1            # 위험한 실수: 다른 프로젝트를 같다고, 또는 반대로
            wrong.append((key, a.document_version_id, "same_project", truth_same, a.same_project, a.reason))
        if not mine:
            if would_add(sub, a):
                stats["add_foreign"] += 1
                wrong.append((key, a.document_version_id, "다른 프로젝트 문서를 넣음", "넣지 않음", "넣음", a.reason))
            continue
        stats["agree_total"] += 1
        if a.agreed in agreed_ok:
            stats["agree_ok"] += 1
        else:
            wrong.append((key, a.document_version_id, "agreed", "/".join(sorted(agreed_ok)), a.agreed, a.reason))
        if date_ok:
            stats["date_total"] += 1
            if a.effective_date == date_ok:
                stats["date_ok"] += 1
            else:
                wrong.append((key, a.document_version_id, "effective_date", date_ok, a.effective_date, a.reason))
        added = would_add(sub, a)
        if add_ok is True:
            stats["should_add"] += 1
            stats["should_add_ok"] += added
            if not added:
                wrong.append((key, a.document_version_id, "넣어야 하는데 후보로 남음", "넣음", "후보", a.reason))
        elif add_ok is False:
            stats["should_skip"] += 1
            stats["should_skip_ok"] += not added
            if added:
                wrong.append((key, a.document_version_id, "넣으면 안 되는데 넣음", "넣지 않음", "넣음", a.reason))
    stats["projects"] += 1

print(json.dumps({"stats": stats, "wrong": wrong}, ensure_ascii=False))

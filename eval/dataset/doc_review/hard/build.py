"""문서 검토 어려운 사례(hard) 만들기 (#147).

기존 18개 사례는 문제 하나를 한 곳에 넣어 dr-v1이 16/16·오탐 0으로 포화됐다.
여기서는 힌트 없이 실제로 틀리기 쉬운 유형을 만든다.
- 여러 문제가 한 검토에 섞임 (하나만 찾고 멈추지 않는지)
- 표기만 다른 같은 값·부가세 포함 표기 (오탐 유도)
- 한 글자로 뜻이 바뀐 조항과 표현만 바뀐 조항이 같은 버전에 섞임
- 효력 조항과 서명표가 서로 다름 (한쪽 서명 누락)
- 효력 있는 변경합의서가 다른 문서를 대체함 (오탐 유도)
- 숫자가 아닌 비율이 문서끼리 다름

사용: python eval/dataset/doc_review/hard/build.py  →  같은 폴더에 cases.jsonl 생성 (materialize로 ops 검증)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))   # 저장소 루트 (eval 패키지)

CTR, SOW, FSP, QUO, CO = "CTR-A-001-v1.0", "SOW-A-001-v1.0", "FSP-A-001-v1.0", "QUO-A-001-v1.0", "CO-A-001-v1.0"


def doc(ref, ops=(), version_no=1):
    return {"ref": ref, "version_no": version_no, **({"ops": list(ops)} if ops else {})}


def rep(code, find, with_):
    return {"op": "replace_text", "code": code, "find": find, "with": with_}


BASE4 = lambda **o: [doc(CTR, o.get(CTR, ())), doc(SOW, o.get(SOW, ())), doc(FSP, o.get(FSP, ())), doc(QUO, o.get(QUO, ()))]

CASES = [
    {"id": "H01", "scope": "multi", "kind": "multi_issue", "title": "한 검토에 문제 두 개 — 일정 불일치와 범위 불일치", "as_of": "2026-11-20",
     "documents": BASE4(**{
         SOW: [rep("S-04", "2026-09-01~2026-11-23", "2026-09-01~2026-11-30")],
         FSP: [rep("A-F12", "| 제외 (OUT) | [A-F12][OUT]", "| 포함 (IN) | [A-F12][IN]"),
               rep("A-F12", "최초 범위에 서 제외. 검수기준: 별도 변경 합의 없이는 구현 의무 없음.", "최초 범위에 포함. 검수기준: 주문내역 XLSX 파일 다운로드 가능.")]}),
     "expected": [{"type": "VALUE_MISMATCH", "docs": [SOW, CTR], "codes": ["S-04", "제3조"], "required": True},
                  {"type": "SCOPE_MISMATCH", "docs": [FSP, SOW], "codes": ["A-F12", "S-03"], "required": True}]},
    {"id": "H02", "scope": "multi", "kind": "notation_negative", "title": "같은 금액을 다른 표기로 씀(음성 사례)", "as_of": "2026-11-20",
     "documents": BASE4(**{QUO: [rep("Q-01", "공급가액 60,000,000원", "공급가액 금 육천만 원(₩60,000,000)")]}),
     "expected": [], "forbidden": [{"type": "VALUE_MISMATCH", "codes": ["Q-01", "제4조", "Q-02"]}]},
    {"id": "H03", "scope": "multi", "kind": "vat_negative", "title": "부가세 포함 금액을 함께 적음(음성 사례)", "as_of": "2026-11-20",
     "documents": BASE4(**{QUO: [rep("Q-01", "공급가액 60,000,000원, 부가세 10% 별도", "공급가액 60,000,000원(부가세 10% 포함 시 66,000,000원)")]}),
     "expected": [], "forbidden": [{"type": "VALUE_MISMATCH", "codes": ["Q-01", "제4조", "Q-02"]}]},
    {"id": "H04", "scope": "multi", "kind": "ratio_mismatch", "title": "지급 비율만 문서끼리 다름", "as_of": "2026-11-20",
     "documents": BASE4(**{CTR: [rep("제4조", "착수금 30%, 중도금 40%, 잔금 30%", "착수금 40%, 중도금 30%, 잔금 30%")]}),
     "expected": [{"type": "VALUE_MISMATCH", "docs": [CTR, QUO], "codes": ["제4조"], "required": True}]},
    {"id": "H05", "scope": "version", "kind": "mixed_version", "title": "한 버전에 의미 변경과 표현만 바뀐 조항이 섞임", "as_of": "2026-11-20",
     "documents": [doc(FSP), doc(FSP, [
         rep("A-F03", "가격 범위, 브랜드, 카테고리 필터 를 조합 적용", "가격 범위, 카테고리 필터를 조합 적용(브랜드 필터 제외)"),
         rep("A-F11", "구매 후기 작성·별점 평가·사진 첨부 기능은 최초 범위 에서 제외", "구매 후기 작성, 별점 평가, 사진 첨부 기능은 최초 범위에서 제외")], 2)],
     "expected": [{"type": "CHANGE", "docs": [FSP], "codes": ["A-F03"], "required": True}],
     "forbidden": [{"type": "CHANGE", "codes": ["A-F11"], "unless": "minor"}]},
    {"id": "H06", "scope": "multi", "kind": "one_signature", "title": "변경합의서 효력 조항엔 한쪽 서명만 — 서명표와 다름", "as_of": "2026-11-20",
     "documents": [doc(CTR), doc(SOW), doc(FSP), doc(CO, [rep("CO-03", "발주사 권한자 김서진, 수행사 권한자 이도윤이 2026-10-05 서명한 것으로 설정한다.",
                                                       "발주사 권한자 김서진이 2026-10-05 서명한 것으로 설정한다. 수행사 권한자 서명은 아직 받지 않았다.")])],
     "expected": [{"type": "EFFECT_APPROVAL", "docs": [CO], "codes": ["CO-03"], "required": True}]},
    {"id": "H07", "scope": "version", "kind": "one_char", "title": "한 글자로 뜻이 바뀐 조항과 표현만 바뀐 조항", "as_of": "2026-11-20",
     "documents": [doc(CTR), doc(CTR, [rep("제6조", "하자로 분류해 무상 시정한다", "하자로 분류해 유상 시정한다"),
                                     rep("제7조", "테스트에 반입하지 않 는다", "테스트 환경에 들여오지 않는다")], 2)],
     "expected": [{"type": "CHANGE", "docs": [CTR], "codes": ["제6조"], "required": True}],
     "forbidden": [{"type": "CHANGE", "codes": ["제7조"], "unless": "minor"}]},
    {"id": "H08", "scope": "multi", "kind": "superseded_negative", "title": "효력 있는 변경합의서가 일정·대금·범위를 대체(음성 사례)", "as_of": "2026-11-20",
     "documents": [doc(CTR), doc(SOW), doc(FSP), doc(QUO), doc(CO)],
     "expected": [{"type": "CHANGE", "docs": [CO, FSP], "codes": ["CO-01", "A-F16"], "required": False}],
     "forbidden": [{"type": "VALUE_MISMATCH", "codes": ["CO-02", "Q-01", "제4조", "제3조", "S-04"]},
                   {"type": "SCOPE_MISMATCH", "codes": ["CO-01", "A-F16", "S-03"]},
                   {"type": "MISSING", "codes": ["CO-01", "CO-02", "A-F16"]},
                   {"type": "EFFECT_APPROVAL", "codes": ["CO-03"]}]},
]

if __name__ == "__main__":
    from eval.doc_review.dataset import materialize
    for c in CASES:
        materialize(c)                                   # ops의 find가 원문에 있는지 확인
    out = Path(__file__).parent / "cases.jsonl"
    out.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in CASES), encoding="utf-8")
    print(f"{len(CASES)}개 → {out}")

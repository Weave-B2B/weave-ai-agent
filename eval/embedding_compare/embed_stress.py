"""임베딩별 Agent2 판정 차이 실험 — 검색이 어려운 조건 (#157).

    python -m eval.embedding_compare.embed_stress run --reps 2      # 색인 + 모델 7개(lexical 포함) × 반복
    python -m eval.embedding_compare.embed_stress score
    python -m eval.embedding_compare.embed_stress run --mode vector --configs text-embedding-3-small   # 벡터 검색만

조건
- ① 문서 수 늘리기: parser_stress wide와 같은 KB(v7). 기준선마다 다른 프로젝트 문서 전부를 섞는다(청크 약 2천 개).
- ② 바꿔 말한 질문: 조항 제목·핵심 단어를 거의 쓰지 않은 고객 말투 사례 13개(P-*)를 기존 28개 항목에 더한다.
  정답 라벨·근거 조항은 조항 원문으로 정했다(검수 전 초안). 정답은 채점에만 쓴다.
검색은 모델마다 하이브리드(단어 + 해당 임베딩), lexical은 단어 검색만. --mode vector는 벡터 검색만(RETRIEVAL_MODE=vector).
출력: data/index/compare/stress/embed_wide/ (벡터 검색만은 runs_vector/)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.embedding_compare import agent2_compare as ac  # noqa: E402
from eval.embedding_compare import parser_stress as ps  # noqa: E402

TF, F = "FSP-TB-001-v2.0", "FSP-KMS-v3.0"
TB, KB = "P-TB:BL-1", "P-KMS:BL-1"


def _case(cid, bl, msg, text, intent, label, codes):
    return (cid, bl, msg, [(text, msg, intent, label, "paraphrase", codes)])


PARAPHRASE = [
    _case("P-01", TB, "짜 준 코스를 종이로 뽑아서 들고 다니고 싶어요. 프린트할 수 있게 받아 갈 방법을 만들어 주세요.",
          "저장 코스 출력용 파일 제공", "change_request", "out_of_scope", [(TF, "TB-F14")]),
    _case("P-02", TB, "다음 달에 제주도 가는데 거기서도 동선 짜 주면 좋겠어요.",
          "제주 지역 동선 추천", "change_request", "out_of_scope", [(TF, "TB-F15")]),
    _case("P-03", TB, "폰 기본 일정 앱에 알아서 들어가 있으면 편하겠어요. 여기서 바꾸면 거기도 따라 바뀌게요.",
          "휴대폰 일정 앱 자동 반영", "change_request", "out_of_scope", [(TF, "TB-F16")]),
    _case("P-04", TB, "마음에 드는 호텔이 나오면 그 자리에서 방 잡고 돈까지 내게 해 주세요.",
          "추천 숙소 즉시 예약·지불", "change_request", "out_of_scope", [(TF, "TB-F17")]),
    _case("P-05", TB, "영어권 친구들도 쓸 수 있게 메뉴랑 대답을 그 친구들 말로 바꿔 주세요.",
          "영어 화면·답변 제공", "change_request", "out_of_scope", [(TF, "TB-F19")]),
    _case("P-06", TB, "우리 쪽 사람이 후기 글을 골라 넣고 빼고 할 수 있는 뒷단 화면이 필요해요.",
          "후기 선별 운영 화면", "change_request", "out_of_scope", [(TF, "TB-F18")]),
    _case("P-07", TB, "찍어 둔 풍경 사진이랑 분위기 비슷한 데를 찾아 주는 건 처음 약속한 데 들어 있는 거 맞죠?",
          "사진 분위기 유사 장소 찾기 포함 여부", "confirmation", "in_scope", [(TF, "TB-F11")]),
    _case("P-08", TB, "키보드 말고 말로 물어봐도 알아듣는 건 원래 해 주기로 한 거죠?",
          "말로 묻기 포함 여부", "confirmation", "in_scope", [(TF, "TB-F12")]),
    _case("P-09", KB, "휴대폰으로 찍은 이력서 이미지도 질문 만드는 데 쓰게 해 주세요.",
          "촬영 이미지 이력서 활용", "change_request", "out_of_scope", [(F, "E-02")]),
    _case("P-10", KB, "연습 끝난 성적표를 파일로 저장해서 인사팀에 메일로 보내고 싶어요.",
          "성적표 파일 저장", "change_request", "out_of_scope", [(F, "E-03")]),
    _case("P-11", KB, "아무 주제로 수다 떨다가도 중간에 그만두고 바로 점수 보게 해 주세요.",
          "주제 없는 대화 중단 후 점수 보기", "change_request", "out_of_scope", [(F, "B-02")]),
    _case("P-12", KB, "목소리로 대답이 나오기까지 얼마나 걸리는지 재서 알려 주세요.",
          "음성 대답 대기 시간 측정", "change_request", "in_scope", [(F, "E-05")]),
    _case("P-13", KB, "외국인 수강생도 성적 페이지 설명을 읽을 수 있게 해 주세요.",
          "성적 페이지 설명 외국어 제공", "change_request", "out_of_scope", [(F, "B-03")]),
]


def setup(mode: str = "hybrid") -> None:
    ps.setup("wide", "v7")                     # wide KB 청크(chunks.json)를 만든다
    out = ps.ROOT_OUT / "embed_wide"
    ac.OUT, ac.KB, ac.EVAL, ac.IDX = out, out / "kb", out / "eval", out / "idx"
    ac.RUNS = out / ("runs" if mode == "hybrid" else "runs_vector")
    ac.CASES = ac.CASES + PARAPHRASE
    if mode == "vector":                       # 임베딩 설정은 그대로, 검색만 벡터로 바꾼다
        env = ac._env
        ac._env = lambda cfg: dict(env(cfg), RETRIEVAL_MODE="vector") if cfg else env(cfg)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("run", "score"))
    ap.add_argument("--configs", nargs="*")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--mode", choices=("hybrid", "vector"), default="hybrid")
    a = ap.parse_args(argv)
    setup(a.mode)
    names = a.configs or [n for n in ac._configs() if a.mode == "hybrid" or ac._configs()[n] is not None]
    if a.cmd == "run":
        ac.build()
        ac.index([n for n in names if ac._configs()[n] is not None])
        ac.run(names, a.reps)
    ac.score()
    return 0


if __name__ == "__main__":
    sys.exit(main())

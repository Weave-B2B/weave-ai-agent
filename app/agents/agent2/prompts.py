"""② 근거 검색·범위 판단 프롬프트 로더.

프롬프트는 버전 폴더(prompts/<버전>/)에 파일로 둔다 (#142).
- plan.txt: 검색 계획 (워크플로 방식)
- judge.txt: 범위 판단 규칙 (워크플로 방식, '검색 충분성' 블록 포함)
- agent_tools.txt: 도구 사용 에이전트 지침 (판단 규칙 앞에 붙는다)
- final.txt: 조사 단계 상한 도달 시 최종 판단 지침 (판단 규칙 앞에 붙는다)
버전은 AGENT2_PROMPT_VERSION (환경변수 → .env → 기본값)으로 고른다.
"""

import os
from pathlib import Path

from dotenv import dotenv_values

DEFAULT_PROMPT_VERSION = "a2-v7"
PROMPT_DIR = Path(__file__).parent / "prompts"
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PROMPT_FILES = ("plan", "judge", "agent_tools", "final")
# 선택 파일 (#144): 묶음 읽기(read_batch>1)일 때만 도구 사용 안내에 덧붙인다. 없는 버전은 빈 문자열
OPTIONAL_FILES = ("read_batch", "multi_action")


def configured_prompt_version() -> str:
    """Agent 2 프롬프트 버전: 프로세스 환경변수 → .env → 기본값."""
    value = os.getenv("AGENT2_PROMPT_VERSION", "").strip()
    if value:
        return value
    env_path = REPOSITORY_ROOT / ".env"
    if env_path.is_file():
        value = str(dotenv_values(env_path).get("AGENT2_PROMPT_VERSION") or "").strip()
        if value:
            return value
    return DEFAULT_PROMPT_VERSION


def available_prompt_versions() -> tuple[str, ...]:
    """프롬프트 폴더에 있는 Agent 2 버전 목록."""
    return tuple(sorted(p.name for p in PROMPT_DIR.iterdir()
                        if p.is_dir() and all((p / f"{name}.txt").is_file() for name in PROMPT_FILES)))


def load_prompts(prompt_version: str | None = None) -> dict[str, str]:
    """한 버전의 Agent 2 시스템 프롬프트를 읽어 조합한다.

    반환 키: PLAN_SYSTEM, JUDGE_SYSTEM, JUDGE_RULES, AGENT_SYSTEM, FINAL_SYSTEM
    """
    version = (prompt_version or configured_prompt_version()).strip()
    folder = PROMPT_DIR / version
    if not all((folder / f"{name}.txt").is_file() for name in PROMPT_FILES):
        available = ", ".join(available_prompt_versions()) or "none"
        raise ValueError(f"Unknown Agent 2 prompt version '{version}'. Available: {available}")
    text = {name: (folder / f"{name}.txt").read_text(encoding="utf-8") for name in PROMPT_FILES}
    optional = {name: (folder / f"{name}.txt").read_text(encoding="utf-8").strip() if (folder / f"{name}.txt").is_file() else ""
                for name in OPTIONAL_FILES}
    judge = text["judge"]
    # 도구 사용 에이전트는 판단 규칙을 그대로 쓰고, 워크플로 전용인 '검색 충분성' 블록만 뺀다
    head, rest = judge.split("\n검색 충분성\n")
    judge_rules = head + "\n질문\n" + rest.split("\n질문\n")[1]
    return {
        "PLAN_SYSTEM": text["plan"],
        "JUDGE_SYSTEM": judge,
        "JUDGE_RULES": judge_rules,
        "AGENT_SYSTEM": text["agent_tools"] + judge_rules,
        "FINAL_SYSTEM": text["final"] + judge_rules,
        "READ_BATCH_NOTE": optional["read_batch"],
        "MULTI_ACTION_NOTE": optional["multi_action"],
    }


PROMPT_VERSION = configured_prompt_version()
_PROMPTS = load_prompts(PROMPT_VERSION)

PLAN_SYSTEM = _PROMPTS["PLAN_SYSTEM"]
JUDGE_SYSTEM = _PROMPTS["JUDGE_SYSTEM"]
_JUDGE_RULES = _PROMPTS["JUDGE_RULES"]
AGENT_SYSTEM = _PROMPTS["AGENT_SYSTEM"]
FINAL_SYSTEM = _PROMPTS["FINAL_SYSTEM"]
READ_BATCH_NOTE = _PROMPTS["READ_BATCH_NOTE"]
MULTI_ACTION_NOTE = _PROMPTS["MULTI_ACTION_NOTE"]

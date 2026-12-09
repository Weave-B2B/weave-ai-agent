"""문서 검토 에이전트 프롬프트 로더 (#91, 버전 관리 #146).

프롬프트는 버전 폴더(prompts/<버전>/)에 파일로 둔다.
- agent.txt: 행동 선택 지침
- final.txt: 단계 한도 도달 시 마무리 지침
버전은 DOC_REVIEW_PROMPT_VERSION (환경변수 → .env → 기본값)으로 고른다.
한 번 평가에 쓴 버전 폴더는 고치지 않고, 바꿀 때는 새 버전을 만든다.
"""

import os
from pathlib import Path

from dotenv import dotenv_values

DEFAULT_PROMPT_VERSION = "dr-v1"
PROMPT_DIR = Path(__file__).parent / "prompts"
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PROMPT_FILES = ("agent", "final")
# 선택 파일 (#148): 비용 실험 설정을 켰을 때만 행동 지침 뒤에 붙인다. 없는 버전은 빈 문자열
OPTIONAL_FILES = ("multi_action", "read_cap")


def configured_prompt_version() -> str:
    """문서 검토 프롬프트 버전: 프로세스 환경변수 → .env → 기본값."""
    value = os.getenv("DOC_REVIEW_PROMPT_VERSION", "").strip()
    if value:
        return value
    env_path = REPOSITORY_ROOT / ".env"
    if env_path.is_file():
        value = str(dotenv_values(env_path).get("DOC_REVIEW_PROMPT_VERSION") or "").strip()
        if value:
            return value
    return DEFAULT_PROMPT_VERSION


def available_prompt_versions() -> tuple[str, ...]:
    return tuple(sorted(p.name for p in PROMPT_DIR.iterdir()
                        if p.is_dir() and all((p / f"{n}.txt").is_file() for n in PROMPT_FILES)))


def load_prompts(prompt_version: str | None = None) -> dict[str, str]:
    """반환 키: AGENT_SYSTEM, FINAL_SYSTEM, MULTI_ACTION_NOTE, READ_CAP_NOTE"""
    version = (prompt_version or configured_prompt_version()).strip()
    folder = PROMPT_DIR / version
    if not all((folder / f"{n}.txt").is_file() for n in PROMPT_FILES):
        available = ", ".join(available_prompt_versions()) or "none"
        raise ValueError(f"Unknown doc review prompt version '{version}'. Available: {available}")
    optional = {n: (folder / f"{n}.txt").read_text(encoding="utf-8").strip() if (folder / f"{n}.txt").is_file() else ""
                for n in OPTIONAL_FILES}
    return {"AGENT_SYSTEM": (folder / "agent.txt").read_text(encoding="utf-8"),
            "FINAL_SYSTEM": (folder / "final.txt").read_text(encoding="utf-8"),
            "MULTI_ACTION_NOTE": optional["multi_action"], "READ_CAP_NOTE": optional["read_cap"]}


PROMPT_VERSION = configured_prompt_version()
_PROMPTS = load_prompts(PROMPT_VERSION)
AGENT_SYSTEM = _PROMPTS["AGENT_SYSTEM"]
FINAL_SYSTEM = _PROMPTS["FINAL_SYSTEM"]
MULTI_ACTION_NOTE = _PROMPTS["MULTI_ACTION_NOTE"]
READ_CAP_NOTE = _PROMPTS["READ_CAP_NOTE"]

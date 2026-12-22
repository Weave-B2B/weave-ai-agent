"""Langfuse 추적 콜백 (#249 시범). 설정이 있을 때만 켜지고, 기본은 로컬 주소만 허용한다.

검토 대상 문서 원문이 프롬프트에 그대로 실리므로 외부 Langfuse(클라우드)로 보내지 않는다.
외부 주소는 LANGFUSE_ALLOW_REMOTE=true 를 명시해야만 쓴다.
"""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


def _enabled(settings: Any) -> bool:
    return bool(settings.langfuse_public_key and settings.langfuse_secret_key and settings.langfuse_host)


def is_local_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in _LOCAL_HOSTS or host.endswith(".localhost")


def langfuse_callbacks(settings: Any) -> list[Any]:
    """LangChain/LangGraph 콜백 목록. 꺼져 있거나 막히면 빈 목록 (추적 실패가 검토를 막지 않는다)."""
    if not _enabled(settings):
        return []
    if not is_local_host(settings.langfuse_host) and not settings.langfuse_allow_remote:
        log.warning("Langfuse 추적 꺼짐: 로컬이 아닌 주소는 LANGFUSE_ALLOW_REMOTE=true 일 때만 쓴다")
        return []
    try:
        from langfuse import Langfuse
        from langfuse.langchain import CallbackHandler
    except ImportError:
        log.warning("Langfuse 추적 꺼짐: requirements-langchain.txt 설치 필요")
        return []
    Langfuse(public_key=settings.langfuse_public_key, secret_key=settings.langfuse_secret_key, host=settings.langfuse_host)
    return [CallbackHandler(public_key=settings.langfuse_public_key)]


def flush(callbacks: list[Any]) -> None:
    """워커 프로세스가 오래 살아도 실행이 끝날 때 바로 보낸다."""
    if not callbacks:
        return
    try:
        from langfuse import get_client
        get_client().flush()
    except Exception:  # 추적 전송 실패는 결과에 영향을 주지 않는다
        log.warning("Langfuse 전송 실패", exc_info=True)

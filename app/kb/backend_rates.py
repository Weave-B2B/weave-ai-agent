"""백엔드 단가표(Rate Card)를 지식베이스로 읽는다 (KB_SOURCE=backend 또는 백엔드 UUID 단가표 ID).

백엔드 내부 API(GET /internal/v1/rate-cards/{rateCardId} 또는 /internal/v1/projects/{projectId}/rate-card)에서
RateCardResponse를 받아 loader.rate_cards() 규격으로 변환한다.
"""
from __future__ import annotations

from decimal import Decimal
import uuid
from typing import Optional

import httpx

from app.indexing.backend import TOKEN_HEADER

ROLES = {"PM", "UX", "FE", "BE", "QA"}
GRADE_LABELS = {"UNSPECIFIED": "등급 미구분", "JUNIOR": "초급", "MID": "중급", "SENIOR": "고급"}
_GRADE_ALIASES = {"주니어": "JUNIOR", "초급": "JUNIOR", "미들": "MID", "미드": "MID", "중급": "MID",
                  "시니어": "SENIOR", "고급": "SENIOR", "MIDDLE": "MID", "등급미구분": "UNSPECIFIED",
                  "미구분": "UNSPECIFIED"}


def normalize_grade(raw: str) -> str | None:
    key = "".join(raw.split()).upper()
    return key if key in GRADE_LABELS else _GRADE_ALIASES.get(key)



class BackendRateError(RuntimeError):
    def __init__(self, message: str, *, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def is_backend_rate_id(rate_card_id: str) -> bool:
    try:
        uuid.UUID(rate_card_id)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


class RateCardClient:
    def __init__(self, base_url: str, service_token: str, *,
                 card_path: str = "/internal/v1/rate-cards/{rate_card_id}",
                 project_path: str = "/internal/v1/projects/{project_id}/rate-card",
                 timeout: float = 10.0,
                 http: Optional[httpx.Client] = None):
        self._card_path = card_path
        self._project_path = project_path
        self._http = http or httpx.Client(base_url=base_url, timeout=timeout)
        self._headers = {TOKEN_HEADER: service_token}

    def fetch_by_id(self, rate_card_id: str) -> Optional[dict]:
        """단가표 ID로 조회. 없으면 None."""
        try:
            resp = self._http.get(self._card_path.format(rate_card_id=rate_card_id), headers=self._headers)
        except httpx.TransportError as e:
            raise BackendRateError(f"백엔드 단가표 조회 실패: {type(e).__name__}") from e
        if resp.status_code == 400 and "RATE_CARD_NOT_FOUND" in resp.text:
            return None
        if resp.status_code >= 400:
            raise BackendRateError(f"백엔드 단가표 조회 오류 {resp.status_code}: {resp.text[:300]}",
                                  status_code=resp.status_code)
        return resp.json()

    def fetch_by_project(self, project_id: str) -> Optional[dict]:
        """프로젝트 ID로 현재 단가표 조회. 없으면 None."""
        try:
            resp = self._http.get(self._project_path.format(project_id=project_id), headers=self._headers)
        except httpx.TransportError as e:
            raise BackendRateError(f"백엔드 프로젝트 단가표 조회 실패: {type(e).__name__}") from e
        if resp.status_code == 400 and "RATE_CARD_NOT_FOUND" in resp.text:
            return None
        if resp.status_code >= 400:
            raise BackendRateError(f"백엔드 프로젝트 단가표 조회 오류 {resp.status_code}: {resp.text[:300]}",
                                  status_code=resp.status_code)
        return resp.json()


def build_rate_client(settings) -> RateCardClient:
    if not settings.project_base_url:
        raise BackendRateError("단가표 백엔드 연동에는 BACKEND_PROJECT_BASE_URL 또는 BACKEND_BASE_URL이 필요합니다.")
    return RateCardClient(
        settings.project_base_url,
        settings.backend_internal_token,
        card_path=settings.backend_rate_card_path,
        project_path=settings.backend_project_rate_card_path,
        timeout=settings.backend_timeout_sec
    )


def _rate_number(value):
    if value is None:
        return None
    d = Decimal(str(value))
    return int(d) if d == int(d) else float(d)


def to_card(resp: dict) -> dict:
    """백엔드 RateCardResponse → loader.rate_cards() 딕셔너리 포맷."""
    currency = resp.get("rateCurrency", "KRW")
    unit = f"{currency}/MD"
    by_role = {}
    for row in resp.get("roleRates", []):
        role = row.get("jobRoleCode")
        if role not in ROLES:
            continue
        grade = row.get("grade") or "UNSPECIFIED"
        if grade not in GRADE_LABELS:
            raise BackendRateError(f"지원하지 않는 단가표 등급: {grade}")
        by_role.setdefault(role, []).append({
            "grade": grade,
            "role_rate_id": row.get("roleRateId"),
            "cost": _rate_number(row.get("internalRate")),
            "price": _rate_number(row.get("sellingRate")),
            "unit": unit,
            "currency": currency,
            "vat_included": False,
        })
    rates = {
        role: {key: value for key, value in single[0].items() if key not in ("role_rate_id", "grade")}
        for role, single in by_role.items() if len(single) == 1
    }
    has_grades = any(len(rows) > 1 or rows[0]["grade"] != "UNSPECIFIED" for rows in by_role.values())
    if has_grades:
        for rows in by_role.values():
            if any(not row["role_rate_id"] for row in rows) or len({row["grade"] for row in rows}) != len(rows):
                raise BackendRateError("단가표의 직군별 등급과 단가 행 ID를 확인해주세요.")
    return {
        "unit": unit,
        "currency": currency,
        "vat_included": False,
        "synthetic": False,
        "hours_per_md": str(resp["hoursPerMd"]) if resp.get("hoursPerMd") is not None else None,
        "rate_card_version_no": resp.get("rateCardVersionNo"),
        "rate_effective_date": resp.get("rateEffectiveDate"),
        "rates": rates,
        **({"grade_rates": by_role} if has_grades else {}),
    }

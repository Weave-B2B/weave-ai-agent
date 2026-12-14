"""a3-wbs-v4(활동별 시간) 모델 응답 예시."""


def activity(**fields):
    return {"name": "응답 필드 수정", "deliverable": "변경된 API 응답", "low_hours": 6, "base_hours": 10, "high_hours": 12,
            "quantity": "API 1개", "hours_reason": "API 1개 수정과 테스트 5건", "low_condition": "기존 정렬 재사용",
            "high_condition": "정렬 방식 변경", "evidence_refs": [], **fields}


def propose(**fields):
    return {"task": "추천 API 조건 변경", "item_numbers": [1], "role": "BE", "assumption": "기존 추천 API를 재사용",
            "rationale": "응답 필드와 테스트만 수정", "activities": [activity()], **fields}


def payload(*lines, **fields):
    return {"estimates": [{"item_numbers": [1], "status": "draft", "lines": list(lines)}], **fields}

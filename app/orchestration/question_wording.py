"""PM-facing presentation only; never decides necessity, scope or blocking."""
import re

PM_WRITING_GUIDANCE = """
주요 독자는 비기술 직군의 프로젝트 매니저(PM)입니다. 개발자에게 지시하는 문장이 아니라 PM이 고객이나 담당자에게 확인할 질문을 쓰세요.
입력 items에 실제로 나온 기능·화면 이름을 사용해 대상을 드러내세요. 이름을 지어내거나 다른 항목의 기능명을 가져오지 마세요.
추상적인 분석 용어·약어·불필요한 전문 용어와 '~여부는 무엇인가요?' 같은 명사 나열을 피하고 일상적인 동사로 물으세요.
날짜·금액·수량·승인 주체·조건·부정 의미를 유지하세요. 표현을 쉽게 만들면서 새로운 확인 사항이나 요구 조건을 추가하지 마세요.
PM이 직접 알 수 없는 경우 answer_owner에 맞는 확인 주체가 누구인지 알기 쉽게 쓰되 질문의 답변 주체는 바꾸지 마세요.
선택 가능한 업무 방식은 짧고 구체적인 선택지로 제공하고, 안전한 후보가 없으면 직접 입력을 유지하세요. 모름·확인 보류는 화면이 제공합니다.
질문 사유는 고객 안내·견적 준비/확정·일정 조율처럼 실제 업무 목적의 한 문장으로 설명하세요. 내부 분석 절차를 설명하지 마세요.
입력에 참고 가정이 있을 때만 같은 뜻을 유지해 자연스러운 문장으로 설명하세요. 없는 가정은 만들지 마세요.
확인되지 않은 내용을 확정 사실로 쓰거나, 참고 가정이 필수 확인을 대신한다고 쓰지 마세요.
"""


def subject_particle(text):
    last = text[-1:] or ''
    return '이' if last and '가' <= last <= '힣' and (ord(last) - 0xAC00) % 28 else '가'


def feature_names(gap, item_text):
    """Only bounded titles of the actual affected items; prose is not an alias."""
    names = []
    for item_id in gap.item_ids:
        value = (item_text or {}).get(item_id, '')
        value = re.sub(r'^\s*\[[^\]]+\]\s*', '', value)
        value = re.split(r'\s+[—–]\s+|\s+-\s+', value, maxsplit=1)[0].strip()
        value = re.sub(r'\s+(?:추가|변경|개선|수정|확인|도입)$', '', value)
        if value and len(value) <= 60 and not re.search(r'[.!?\n]|합니다|습니다|해야|라고', value):
            names.append(value)
    # Multiple targets must not be narrowed to one by a presentation rewrite.
    return list(dict.fromkeys(names)) if len(set(names)) == 1 else []


def pm_reason(decision):
    """Ground the displayed purpose in Gate metadata, not unverified Writer prose."""
    outputs = set(decision.affected_outputs)
    if decision.gap_type == 'schedule':
        return '고객에게 요청한 날짜까지 반영할 수 있는지 안내하기 위해 확인이 필요해요.'
    if decision.gap_type == 'pricing_policy':
        return '고객에게 안내할 견적 금액을 확정하기 위해 확인이 필요해요.'
    if decision.gap_type == 'contract_evidence':
        return '고객과 합의한 내용을 확인하고 견적에 반영할 범위를 정하기 위해 필요해요.'
    if 'scope' in outputs:
        return '고객과 이번에 반영할 기능의 범위를 맞추기 위해 확인이 필요해요.'
    if 'schedule' in outputs:
        return '고객과 반영 일정을 조율하기 위해 확인이 필요해요.'
    if outputs & {'pricing', 'effort'}:
        return '필요한 작업량을 확인하고 견적을 준비하기 위해 확인이 필요해요.'
    if 'feasibility' in outputs:
        return '고객에게 요청한 기능을 제공할 수 있는지 안내하기 위해 확인이 필요해요.'
    return '요청하신 내용을 정확히 반영하기 위해 확인이 필요해요.'


def reference_assumption(text, *, reference_only=False):
    text = ' '.join((text or '').split()).strip()
    if not text:
        return None
    if reference_only:
        return f'참고로 생각해 볼 수 있는 가정이에요: {text.rstrip(".")}.'
    if re.search(r'(?:다|요)[.!]?$', text):
        return text
    return f'우선 다음을 가정하고 검토할게요: {text.rstrip(".")}.'


def unresolved_text(need, block_level='none'):
    if need.endswith('?'):
        message = f'아직 답변을 확인하지 못했어요. 확인할 내용: {need}'
    else:
        need = need.rstrip('.?')
        topic = '은' if subject_particle(need) == '이' else '는'
        message = f'{need}{topic} 아직 확인되지 않았어요.'
    continuation = {
        'run': '이 내용이 확인되면 검토를 이어갈 수 있어요.',
        'item': '이 항목은 확인 후 반영하고, 확인된 다른 항목부터 검토할게요.',
        'final_review': '확인할 수 있는 부분부터 검토하되, 최종 확정은 답변 후 진행해요.',
        'none': '가능한 부분부터 검토하고, 확인 후 반영할게요.',
    }
    return message + ' ' + continuation[block_level]

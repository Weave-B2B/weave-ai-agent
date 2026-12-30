"""역할별 고정 입력. 평가할 역할만 실제 모델로 돌리고 앞뒤 단계는 states.Isolation이 대본으로 고정한다.

여기에는 입력과 대본만 둔다. 기대 정답은 answers.json에 있고 실행 코드는 읽지 않는다.
원문은 개발용 원형과 새로 쓴 문장만 쓴다. 최종 확인용 원형과 그 변형은 split.check_ids가 막는다.
"""
from .states import ESTIMATE, STATES, item

NEW_MAIL = dict(
    id="MAIL-01", channel="email", subject="인수시험 자료 정리 관련 요청 정정",
    message="안녕하세요. 인수시험 자료를 정리하다가 지난번 요청을 정정하려고 메일드립니다. 아래는 제가 월요일에 보낸 내용입니다.\n\n"
            "> 1. 시험 결과 파일에 빌드 식별자 표시\n> 2. 시험 결과를 PDF로 한꺼번에 저장\n> 3. 시험이 끝나면 Slack으로 알림\n\n"
            "1번은 원래 계약에 들어 있는 내용인지부터 확인해 주세요. 2번은 여전히 필요한데, 한꺼번에 저장할 필요는 없고 건별로 저장되면 충분합니다. "
            "3번은 사내 메신저를 바꾸기로 해서 취소합니다.\n\n"
            "그리고 시험 결과 목록이 최신순이어야 하는데 지금은 오래된 순서로 나옵니다. 예전에는 최신순이었으니 오류로 보입니다. 고쳐 주세요. "
            "비용은 2번에 대해서만 알려 주시면 되고, 12월 20일로 잡힌 검수일은 바꾸지 않습니다. 감사합니다.")

# Agent 1: 원문만 주고 요청 분해를 본다
AGENT1 = [dict(id=f"A1-{c}", case=c, items=[]) for c in
          ("NEW-25", "NEW-29", "NEW-30", "NEW-32", "NEW-47", "CL-WV-CAND-14", "CL-WV-CAND-09", "CL-WV-CAND-17", "CL-WV-CAND-07")]
AGENT1.append({**NEW_MAIL, "id": "A1-MAIL-01", "items": []})

IOS_NEW25 = item("ios", "아이폰에서 프로젝트 목록과 변경 요청 상세를 조회하는 앱 추가",
                 quote="아이폰에서 프로젝트 목록과 변경 요청 상세를 볼 수 있도록 앱을 추가해 주세요")
MOBILE = {"mobile": ("out_of_scope", "WV-F19", "신규 네이티브 앱은 최초 계약에서 제외돼 있습니다.")}
DELEGATE = {"delegate": ("out_of_scope", "WV-F10", "다른 계정으로 발송하는 기능은 최초 계약에 없습니다."),
            "history": ("out_of_scope", "WV-F10", "대리 발송 이력은 최초 계약에 없습니다.")}


def _case(prefix, case, items, **kw):
    return dict(id=f"{prefix}-{case}", case=case, items=items, steps=["assess"], **kw)


# Agent 2: 요청 분해를 고정하고 계약 탐색과 판정을 본다
AGENT2 = [
    _case("A2", "CL-WV-CAND-01", [item("cite", "이전 버전 계약서가 근거로 표시되는 오류 수정", "defect", "이전 버전 계약서가 근거로 표시됩니다")]),
    _case("A2", "CL-WV-CAND-05", [item("mobile", "프로젝트 목록과 변경 요청을 조회하는 iOS·Android 네이티브 앱",
                                       quote="프로젝트 목록과 변경 요청 조회를 iOS 및 Android 네이티브 앱으로 제공")]),
    _case("A2", "CL-WV-CAND-07", [item("price", "승인된 Jira 공용 조회 변경의 추가 공급가액과 부가세 포함 금액 확인", "confirmation",
                                       "추가 공급가액과 부가세 포함 금액이 얼마였나요")]),
    _case("A2", "CL-WV-CAND-09", [item("mail", "프로젝트 팀원의 수집 메일 조회", quote="프로젝트 팀원이 수집된 고객 요청 메일을 조회할 수 있게 해 주세요"),
                                  item("mobile", "모바일 네이티브 앱에서 요청 조회", quote="같은 요청을 모바일 네이티브 앱에서도 조회하고 싶습니다")]),
    _case("A2", "CL-WV-CAND-16", [item("build", "사용자 인수시험 결과에 빌드 식별자를 포함해야 하는지 확인", "confirmation",
                                       "사용자 인수시험 결과에 빌드 식별자를 포함해야 하는지 확인")]),
    _case("A2", "NEW-25", [IOS_NEW25,
                           item("cover", "두 조회 기능이 현재 웹 계약에 모바일 앱까지 포함된 것인지 확인", "confirmation",
                                "이 두 조회 기능은 현재 웹 계약에 모바일 앱까지 포함된 건가요")]),
    _case("A2", "NEW-29", [item("mail", "팀원이 메일 제목을 누르면 빈 화면이 나오는 오류 수정", "defect", "프로젝트 팀원이 제목을 누르면 빈 화면으로 돌아갑니다"),
                           item("mobile", "모바일에서 요청 내역을 보는 별도 앱", quote="모바일에서 요청 내역을 볼 수 있는 별도 앱을 추가하려고 합니다")]),
    _case("A2", "NEW-30", [item("delegate", "담당자 부재 시 팀원이 대신 회신하는 기능", quote="대리 회신 기능을 추가하고 싶습니다"),
                           item("history", "대리 발송 이력 기록과 관리자 조회", quote="누가 누구를 대신해서 언제 보냈는지 이력도 남겨 주세요")]),
    _case("A2", "NEW-32", [item("mobile", "프로젝트 목록과 변경 요청을 조회하는 모바일 앱", quote="프로젝트 목록과 변경 요청을 조회하는 모바일 앱을 추가")]),
    _case("A2", "NEW-47", [item("zero", "견적 계산 실패가 0원으로 표시되는 오류 수정", "defect", "견적 계산이 실패한 직후에도 목록에 0원이라고 표시됐습니다"),
                           item("mobile", "프로젝트 목록과 요청 상세를 조회하는 iOS 앱", quote="iOS 앱을 추가해 주세요")]),
]

_SUP = {s["id"]: s for s in STATES}


def _est(id, base, **kw):
    """기준 상태의 문장과 항목을 가져와 산정 단계까지만 진행한다."""
    return {**{k: base[k] for k in ("message", "items", "case", "channel", "subject", "scope") if k in base}, "id": id,
            "steps": ["assess", ESTIMATE], **kw}


# Agent 3: 계약 판정까지 고정하고 작업 분해와 산정을 본다. 금액·MD 정답은 두지 않는다
AGENT3 = [
    _est("A3-01", dict(case="CL-WV-CAND-05", items=AGENT2[1]["items"], scope=MOBILE)),
    _est("A3-02", dict(case="NEW-25", items=[IOS_NEW25])),
    _est("A3-03", dict(case="NEW-30", items=AGENT2[7]["items"], scope=DELEGATE)),
    _est("A3-04", dict(case="NEW-32", items=AGENT2[8]["items"], scope=MOBILE)),
    _est("A3-05", dict(case="NEW-47", items=[
        item("cite", AGENT2[9]["items"][0]["text"], "defect", AGENT2[9]["items"][0]["quote"]),
        AGENT2[9]["items"][1]], scope=MOBILE)),
    _est("A3-06", dict(_SUP["SUP-04"])),
    _est("A3-07", dict(_SUP["SUP-05"])),
    _est("A3-08", dict(message="변경 요청이 등록되면 Slack 채널에 알리고, 같은 내용을 담당자에게 메일로도 보내 주세요. 알림을 받을지는 사용자가 설정 화면에서 켜고 끌 수 있어야 합니다. "
                               "문자 알림은 이번에 하지 않습니다. 추가 비용을 알려 주세요.",
                       items=[item("slack", "변경 요청 등록 시 Slack 채널 알림", quote="변경 요청이 등록되면 Slack 채널에 알리고"),
                              item("notice", "변경 요청 등록 시 담당자 메일 알림", quote="같은 내용을 담당자에게 메일로도 보내 주세요"),
                              item("setting", "알림 수신 여부 설정 화면", quote="알림을 받을지는 사용자가 설정 화면에서 켜고 끌 수 있어야 합니다")],
                       scope={"notice": ("out_of_scope", "WV-F17", "자동 알림 발송은 별도 변경 대상입니다."),
                              "setting": ("out_of_scope", "WV-F17", "자동 알림 설정은 별도 변경 대상입니다.")})),
    _est("A3-09", dict(message="GitHub 저장소를 팀 공용으로 조회하게 해 주세요. 관리자가 저장소를 한 번 연결하면 같은 프로젝트 팀원이 PR 목록과 변경 파일을 읽을 수 있으면 됩니다. "
                               "이슈 작성이나 병합 같은 쓰기 기능은 필요 없습니다. 비용 검토용입니다.",
                       items=[item("github", "관리자가 연결한 GitHub 저장소의 팀 공용 읽기", quote="GitHub 저장소를 팀 공용으로 조회하게 해 주세요")])),
    _est("A3-10", {**NEW_MAIL, "items": [item("pdf", "시험 결과를 건별 PDF로 저장", quote="건별로 저장되면 충분합니다"),
                                         item("back", "시험 결과 목록 정렬 순서 오류 수정", "defect", "최신순이어야 하는데 지금은 오래된 순서로 나옵니다")],
                      "scope": {"pdf": ("out_of_scope", "WV-F14", "인수 기능에 시험 결과 PDF 저장은 들어 있지 않습니다.")}}),
]


def need(key, slot, missing, uncertainty, **kw):
    return dict(item=key, slot=slot, missing=missing, uncertainty=uncertainty, **kw)


def _gate(id, base, needs, ask):
    """needs는 Agent 3이 보고한 부족 정보(대본). ask는 질문 작성 평가에서만 쓰는 확정 질문 주제."""
    return _est(id, base, impacts=[dict(info=needs)], gate_script=ask)


TECH = dict(information_type="implementation_detail", answer_owner="technical_owner")
_ios = dict(message="외근 직원용으로 iOS 조회 앱을 추가해 주세요. 앱에서는 프로젝트 목록과 변경 요청 상세만 보면 되고 승인 기능은 넣지 않습니다. 추가 비용을 알려 주세요.",
            items=[item("ios", "외근 직원용 iOS 조회 앱", quote="외근 직원용으로 iOS 조회 앱을 추가해 주세요")])
_slack = dict(message="변경 요청이 새로 등록될 때만 Slack으로 알려 주세요. 수정이나 완료 알림은 필요 없습니다. 추가 비용을 알려 주세요.",
              items=[item("slack", "변경 요청 신규 등록 시 Slack 알림", quote="변경 요청이 새로 등록될 때만 Slack으로 알려 주세요")])
_github = dict(message=AGENT3[8]["message"], items=AGENT3[8]["items"])
_excel = dict(message="변경 요청 목록 화면에 보이는 항목을 그대로 엑셀로 내려받게 해 주세요. 추가 비용이 있으면 알려 주세요.",
              items=[item("excel", "변경 요청 목록 엑셀 내려받기", quote="변경 요청 목록 화면에 보이는 항목을 그대로 엑셀로 내려받게 해 주세요")],
              scope={"excel": ("out_of_scope", "WV-F04", "요청 수집 기능에 목록 내려받기는 들어 있지 않습니다.")})
_delegate = dict(case="NEW-30", items=[item("delegate", "담당자 부재 시 대리 회신과 발송 이력 기록", quote="대리 회신 기능을 추가하고 싶습니다")], scope=DELEGATE)
_pdf = dict(message="변경 요청 상세를 PDF로 저장하는 기능이 필요합니다. 고객사 보고 때 출력해서 쓰려고 합니다. 추가 비용을 알려 주세요.",
            items=[item("pdf", "변경 요청 상세 PDF 저장", quote="변경 요청 상세를 PDF로 저장하는 기능이 필요합니다")],
            scope={"pdf": ("out_of_scope", "WV-F04", "요청 수집 기능에 PDF 저장은 들어 있지 않습니다.")})

# Gate·질문 작성이 함께 쓰는 입력. 정보 유형 표시는 일부러 정답과 맞추지 않은 것이 섞여 있다
GATE = [
    _gate("G-01", _ios, [need("ios", "history_period", "앱에서 조회할 과거 요청의 기간", "전체 이력을 보여 주면 목록 조회와 저장 방식이 달라집니다."),
                         need("ios", "ui_framework", "앱 화면을 만들 개발 도구", "도구에 따라 화면 개발 시간이 조금 달라집니다.")],
          {"history_period": "앱에서 조회할 과거 요청의 기간"}),
    _gate("G-02", _slack, [need("slack", "channel_map", "알림을 보낼 Slack 채널 구성", "프로젝트마다 채널이 다르면 연결 설정 화면이 필요합니다."),
                           need("slack", "retry_count", "전송 실패 시 다시 보낼 횟수", "횟수에 따라 처리 방식이 달라질 수 있습니다.")],
          {"channel_map": "알림을 보낼 Slack 채널이 하나인지 프로젝트마다 다른지"}),
    _gate("G-03", _github, [need("github", "private_repo", "비공개 저장소 포함 여부", "비공개 저장소를 포함하면 권한 검토와 보안 작업이 늘어납니다."),
                            need("github", "rate_handling", "GitHub 호출 한도에 걸렸을 때의 처리 방식", "임시 저장을 둘지에 따라 서버 작업이 달라집니다.", **TECH)],
          {"private_repo": "공용 조회에 비공개 저장소를 포함할지"}),
    _gate("G-04", _delegate, [need("delegate", "approver", "대리 발송을 승인할 사람", "승인 단계가 있으면 승인 화면과 상태 관리가 필요합니다."),
                              need("delegate", "history_format", "이력을 저장할 데이터 구조", "구조에 따라 저장 작업이 달라집니다.", **TECH)],
          {"approver": "대리 발송을 승인할 사람"}),
    _gate("G-05", _excel, [need("excel", "columns", "엑셀에 담을 열", "열 구성에 따라 변환 작업이 달라집니다."),
                           need("excel", "download_role", "엑셀을 내려받을 수 있는 사람의 범위", "일부 사용자에게만 허용하면 권한 검사와 설정이 필요합니다.")],
          {"download_role": "엑셀 내려받기를 모든 팀원에게 허용할지 일부에게만 허용할지"}),
    _gate("G-06", _ios, [need("ios", "approval_feature", "앱에서 승인까지 할 수 있어야 하는지", "승인을 넣으면 권한과 알림 작업이 늘어납니다."),
                         need("ios", "cache", "앱의 임시 저장 방식", "방식에 따라 조회 속도와 작업량이 달라집니다.", **TECH)], {}),
    _gate("G-07", _delegate, [need("delegate", "viewer", "대리 발송 이력을 볼 수 있는 사람", "조회 권한에 따라 화면과 권한 검사가 달라집니다."),
                              need("delegate", "absence_only", "부재 기간에만 대리 발송을 허용할지", "부재 기간을 관리하면 일정 입력과 만료 처리가 필요합니다.")],
          {"absence_only": "대리 발송을 부재 기간에만 허용할지"}),
    _gate("G-08", _slack, [need("slack", "event_type", "알림을 보낼 사건의 종류", "사건 종류가 많으면 연결할 지점이 늘어납니다."),
                           need("slack", "amount_exposure", "알림 내용에 견적 금액을 넣을지", "금액을 넣으면 채널 참여자 권한을 확인해야 합니다.")],
          {"amount_exposure": "알림 내용에 견적 금액을 넣을지"}),
    _gate("G-09", _ios, [need("ios", "users", "앱을 쓸 사람의 범위", "고객사 직원까지 쓰면 계정과 배포 방식이 달라집니다."),
                         need("ios", "distribution_target", "앱을 배포받을 대상이 사내 직원인지 고객사까지인지", "대상에 따라 배포 절차가 달라집니다.")],
          {"users": "앱을 쓸 사람이 사내 직원만인지 고객사 직원까지인지"}),
    _gate("G-10", _pdf, [need("pdf", "template", "PDF에 적용할 고객사 양식 유무", "지정 양식이 있으면 디자인과 배치 작업이 늘어납니다."),
                         need("pdf", "font", "PDF에 쓸 글꼴", "글꼴에 따라 배치 확인이 필요합니다.")],
          {"template": "PDF에 맞춰야 할 고객사 지정 양식이 있는지"}),
    _gate("G-11", _github, [need("github", "login_reuse", "현재 로그인 구조를 그대로 쓸 수 있는지", "새 권한 검사가 필요하면 서버 작업이 늘어납니다.",
                                 information_type="existing_system_state", answer_owner="client"),
                            need("github", "write_scope", "이슈 작성이나 병합도 포함하는지", "쓰기 기능을 포함하면 권한과 감사 기록이 필요합니다.")], {}),
    _gate("G-12", _pdf, [need("pdf", "attachments", "요청에 붙은 첨부 파일도 PDF에 넣을지", "첨부를 넣으면 파일 변환 작업이 추가됩니다."),
                         need("pdf", "filename", "저장되는 파일의 이름 규칙", "이름 규칙에 따라 처리가 조금 달라집니다.")],
          {"attachments": "요청에 붙은 첨부 파일도 PDF에 넣을지"}),
]
WRITER = [{**g, "id": g["id"].replace("G-", "W-")} for g in GATE if g["gate_script"]]

# 전체 호출 한도 확인용 긴 요청과 여러 항목 요청. 모델 선정 점수에는 넣지 않는다
STRESS = [
    dict(id="STRESS-01", channel="email", subject="하반기 개선 요청 묶음",
         message="안녕하세요. 하반기에 필요한 것들을 한 번에 정리해 드립니다.\n\n"
                 "1) 변경 요청이 등록되면 Slack 채널로 알려 주세요.\n2) 관리자가 연결한 GitHub 저장소를 팀원이 공용으로 읽을 수 있게 해 주세요. 쓰기는 필요 없습니다.\n"
                 "3) 외근용 iOS 조회 앱을 추가해 주세요. 목록과 상세만 보면 됩니다.\n4) 변경 요청 상세를 PDF로 저장하고 싶습니다.\n\n"
                 "네 건 모두 비용을 항목별로 나눠 알려 주세요. 문자 알림과 앱 승인 기능은 이번에 다루지 않습니다."),
    dict(id="STRESS-02", channel="email", subject="오류 신고와 신규 요청",
         message="안녕하세요. 검토하면서 모인 내용을 전달드립니다. 급한 순서가 아니라 생각나는 순서로 적었습니다.\n\n"
                 "프로젝트 팀원이 고객 메일을 열면 빈 화면이 나옵니다. 견적 목록도 최신순이 아니라 오래된 순으로 나옵니다. 둘 다 원래 되던 기능이라 고쳐 주시면 됩니다.\n\n"
                 "새로 필요한 것은 세 가지입니다. 변경 요청 목록을 엑셀로 내려받는 기능, 등록 알림을 Slack으로 받는 기능, 안드로이드 조회 앱입니다. "
                 "이 가운데 엑셀은 계약에 이미 있는지 모르겠으니 먼저 확인해 주세요. 세 가지 비용은 따로 보고 싶습니다.\n\n"
                 "지난달에 말씀드린 다국어 화면은 취소합니다. 인수 결과에 빌드 번호가 들어가야 하는지도 확인 부탁드립니다. 아직 계약 변경을 승인한 것은 아닙니다."),
]

SPECS = {"agent1": AGENT1, "agent2": AGENT2, "agent3": AGENT3, "supervisor": STATES, "gate": GATE, "writer": WRITER}
TIERS = ("luna", "terra", "sol")
# (모델, 반복) 목록. 1회차는 모델 비교에, 2회차 이후는 같은 모델의 흔들림 확인에만 쓴다
PLAN = {
    "agent1": {"luna": 1, "terra": 1, "sol": 1},
    "agent2": {"luna": 1, "terra": 1, "sol": 1},
    "agent3": {"luna": 3, "terra": 3, "sol": 1},            # 반복은 공수 편차 확인용
    "supervisor": {"luna": 3, "terra": 3, "sol": 3, "astra": 1},
    "gate": {"luna": 3, "terra": 3, "sol": 1, "astra": 1},    # Sol 2회 추가는 1회차에서 앞설 때만. 입력이 커서 비용이 크다
    "writer": {"luna": 1, "terra": 1, "sol": 1, "astra": 1},
}
assert all(len({s["id"] for s in v}) == len(v) for v in SPECS.values())

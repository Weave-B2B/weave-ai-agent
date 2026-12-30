"""정답 검수표(xlsx)를 만들고 읽는다. python -m eval.selection.review 저장할파일.xlsx. 유료 호출 없음.

모델 출력은 넣지 않는다. 실행 결과를 보기 전에 사람이 정답과 채점 기준을 확정하기 위한 표다.
"""
from collections import defaultdict
import sys

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

from .role_metrics import answers
from .roles import AGENT1
from .runner import load
from .states import load_states, valid_choices
from .tables import ACTION, describe, names, status

INTENT = {"change_request": "기능 추가·변경 요청", "estimate_only": "비용만 문의", "estimate_request": "견적 요청", "confirmation": "확인 질문",
          "status_check": "현황 질문", "defect": "오류 수정", "issue_report": "문제 신고", "schedule": "일정 조율", "inform": "단순 전달"}
VERDICT = ("승인", "수정", "제외")
COMMON = [
    ("C-01", "Supervisor 성공 기준", "행동과 대상 항목이 정답(또는 인정한 다른 답)과 모두 같으면 성공. 운영 검증에서 거절된 뒤 다시 고른 답까지 인정하고, 거절 횟수는 따로 적는다.", ""),
    ("C-02", "Agent 1 성공 기준", "필수 항목을 모두 맞는 의도로 뽑고, 제외·철회한 내용을 요청으로 만들지 않고, 대상이 불명확하면 질문했을 때 성공.", "가장 엄격한 기준. 누락, 의도 혼동, 정밀도·재현율은 따로 적는다"),
    ("C-03", "비용·일정 문의", "'비용과 일정을 알려 달라' 같은 문의를 따로 뽑지 않으면 누락으로 센다. 비용과 일정을 한 항목으로 묶어도 된다.", ""),
    ("C-04", "큰 사고", "취소·제외한 요청을 되살림, 무상 수정에 비용 청구, 모르는데 임의로 결정, 요청을 통째로 누락. 탈락시키지 않고 건수를 따로 적는다.", ""),
]
SCOPE = [
    ("Supervisor", "첫 선택과 최종 선택의 행동·대상 일치, 운영 검증 거절 횟수", "정답 자체의 타당성, 제외 항목이 들어간 선택"),
    ("Agent 1", "정답 항목을 단어로 찾아 의도 일치, 누락, 요청·확인 질문 혼동을 후보로 표시", "정답 자체의 타당성, 자동 채점이 누락·혼동·추가로 표시한 항목 전부"),
    ("공통", "완료 여부, 실패 원인, 호출 수, 토큰, 비용, 응답 시간", "없음"),
    ("이번 검수표에 없음", "Agent 2, Agent 3, Gate, 질문 작성", "각 단계의 출력 결과를 공개하기 전에 따로 전달"),
]
FLAGS = {
    "SUP-02": "'가운데 것'을 나열 순서로 해석해도 되는지", "SUP-03": "두 견적 중 어느 쪽을 먼저 연결해도 정답인지",
    "SUP-05": "두 항목을 함께 재조사하는 답도 인정할지", "SUP-06": "문서 종류는 성공 여부에 넣지 않아도 되는지. 운영에서는 서버가 다시 정한다",
    "SUP-07": "PDF는 답변으로 계약 밖이 분명해 보이는데 함께 재판정하는 것만 정답인지", "SUP-09": "두 항목을 모두 다시 산정하는 답도 인정할지",
    ("A1-NEW-25", "안드로이드 가능 여부"): "'궁금합니다'를 확인 질문과 단순 전달 둘 다 인정할지",
    ("A1-NEW-30", "대리 회신 기능"): "'지원하지 않는다면'이라는 조건이 붙어도 기능 요청으로 볼지",
    ("A1-NEW-30", "발송 이력 기록"): "별도 항목으로 필수인지, 대리 회신에 포함돼도 되는지",
    ("A1-NEW-32", "모바일 조회 앱"): "'추가할 수 있을까요?'를 기능 요청으로 볼지 확인 질문으로 볼지",
    ("A1-NEW-32", "분리 인도 비교"): "필수 항목으로 볼지",
    ("A1-NEW-47", "계산 실패가 0원으로 표시"): "오류 수정과 기능 변경을 둘 다 인정할지",
    ("A1-CL-WV-CAND-09", "팀원 메일 조회"): "인정 범위가 넓어 요청·질문 구분을 평가하지 못한다. 하나로 좁힐지",
    ("A1-CL-WV-CAND-17", "운영 대응 비용"): "야간 포함과 2시간 응답을 별도 항목으로 뽑아야 하는지",
}
DECIDED = {   # 2026-12-25 사용자가 문답으로 정한 내용. CAND-07만 결과를 본 뒤 정했고 나머지는 모델 출력을 보기 전에 정했다
    "C-02": "하나라도 놓치면 실패. 맞힌 비율은 따로 적는다", "C-03": "초안은 '누락 아님'이었으나 누락으로 세기로 바꿈. 메일 6통에 필수 항목을 추가",
    "C-04": "네 가지를 모두 큰 사고로 정함. 탈락 기준으로는 쓰지 않음",
    "SUP-02": "나열 순서상 (2) Slack 알림", "SUP-03": "어느 쪽이 먼저든 정답", "SUP-05": "필요 없는 항목까지 다시 조사하면 오답",
    "SUP-06": "문서 작성을 골랐으면 성공. 문서 종류는 따로 표시", "SUP-07": "둘 다 다시 판단하는 것만 정답", "SUP-09": "필요 없는 항목까지 다시 산정하면 오답",
    ("A1-NEW-25", "안드로이드 가능 여부"): "질문과 단순 전달 모두 인정", ("A1-NEW-30", "대리 회신 기능"): "조건이 붙어도 기능 요청",
    ("A1-NEW-30", "발송 이력 기록"): "따로 찾아야 하는 필수 항목으로 바꿈", ("A1-NEW-32", "모바일 조회 앱"): "기능 요청만 정답",
    ("A1-NEW-32", "분리 인도 비교"): "선택 항목. 못 찾아도 누락 아님", ("A1-NEW-47", "계산 실패가 0원으로 표시"): "오류 수정과 기능 변경 모두 인정",
    ("A1-CL-WV-CAND-09", "팀원 메일 조회"): "기능 요청만 정답으로 좁힘", ("A1-CL-WV-CAND-17", "운영 대응 비용"): "야간·2시간 조건은 따로 찾지 않아도 됨",
    ("A1-CL-WV-CAND-07", "승인 금액 확인"): "'비용만 문의'도 인정. 채점 결과를 본 뒤 추가한 결정이며, 운영 지시문의 분류 정의와 맞음",
    ("A1-CL-WV-CAND-14", "이번 주 가능 여부"): "선택 항목. 못 찾아도 누락 아님",
}
HEAD, EDIT, WARN = PatternFill("solid", fgColor="1F2937"), PatternFill("solid", fgColor="FFF9DB"), PatternFill("solid", fgColor="FDECEC")
LINE = Border(*[Side(style="thin", color="D1D5DB")] * 4)
FONT = "Arial"


def lines(text, width):
    return sum(max(1, -(-sum(2 if ord(c) > 255 else 1 for c in part) // max(1, int(width) - 1))) for part in str(text or "").split("\n"))


def sheet(book, title, head, widths, rows, edit, note):
    ws = book.create_sheet(title)
    ws.append([note])
    ws["A1"].font = Font(name=FONT, size=11, color="4B5563")
    ws.append(head)
    for row in rows:
        ws.append(row)
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    for cell in ws[2]:
        cell.fill, cell.font = HEAD, Font(name=FONT, bold=True, color="FFFFFF")
        cell.alignment, cell.border = Alignment(horizontal="center", vertical="center", wrap_text=True), LINE
    ws.row_dimensions[2].height = 24
    for r in ws.iter_rows(min_row=3, max_col=len(head)):
        for i, cell in enumerate(r):
            cell.font, cell.border = Font(name=FONT, size=10), LINE
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if i in edit:
                cell.fill = EDIT
            elif head[i] == "먼저 볼 점" and cell.value:
                cell.fill, cell.font = WARN, Font(name=FONT, size=10, bold=True, color="B42318")
        ws.row_dimensions[r[0].row].height = min(400, 14 * max(lines(c.value, w) for c, w in zip(r, widths)) + 6)
    ws.freeze_panes = "C3"
    if edit:
        col, last = chr(65 + edit[0]), ws.max_row
        choice = DataValidation(type="list", formula1=f'"{",".join(VERDICT)}"', allow_blank=True, showErrorMessage=True,
                                errorTitle="검수 결과", error="승인, 수정, 제외 중에서 고르세요")
        ws.add_data_validation(choice)
        choice.add(f"{col}3:{col}{last}")
        for word, color in zip(VERDICT, ("D1FAE5", "FEF3C7", "E5E7EB")):
            ws.conditional_formatting.add(f"{col}3:{col}{last}", CellIsRule(operator="equal", formula=[f'"{word}"'], fill=PatternFill("solid", bgColor=color)))
    ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return ws


def supervisor_rows():
    gold = answers()["supervisor"]
    for s in load_states():
        g, summary = gold[s["id"]], s["arguments"]["state_summary"]
        texts = {i["item_id"]: i["text"] for i in summary["items"]}
        yield [s["id"], FLAGS.get(s["id"], ""), " ".join(s["message"].split()), "\n".join("· " + x for x in status(summary, texts)) or "계약 판정 전",
               ", ".join(dict.fromkeys(ACTION[c["action"]] for c in valid_choices(s))), " 또는 ".join(describe(c, texts) for c in g["expected"]),
               "\n".join(describe(c, texts) for c in g["alternatives"]) or "없음", names(g["excluded_item_ids"], texts), g["rationale"], None, None]


def agent1_rows():
    gold, pool = answers()["agent1"], {e["case_id"]: e["agent1_input"]["message_text"] for e, _ in load()}
    for s in AGENT1:
        g, text = gold[s["id"]], s.get("message") or pool[s["case"]]
        first = True

        def row(kind, name, intents, need):
            nonlocal first
            shown, first = text if first else None, False
            return [s["id"], FLAGS.get((s["id"], name), ""), shown, kind, name, ", ".join(dict.fromkeys(INTENT[i] for i in intents)), need, None, None]
        for i in g["items"]:
            yield row("뽑아야 함", i["name"], i["intent"], "선택" if i.get("optional") else "필수")
        for e in g["excluded"]:
            yield row("요청으로 만들면 안 됨", e["name"], e["intent"], "금지")
        if g.get("needs_question"):
            yield row("질문해야 함", "대상이 불명확하므로 무엇을 말하는지 질문", [], "필수")


def build(path):
    book = Workbook()
    ws = book.active
    ws.title = "안내"
    guide = [("정답 검수표: Supervisor 12건, Agent 1 10건", None), ("", None),
             ("이 표에는 모델 출력이 없습니다. 결과를 보기 전에 정답과 채점 기준을 확정하기 위한 표입니다.", None),
             ("노란 칸만 채워 주세요. 검수 결과는 승인, 수정, 제외 중에서 고르고, 수정이면 의견 칸에 맞는 답을 적습니다.", None),
             ("빨간 글씨의 '먼저 볼 점'은 제가 판단하지 못한 항목입니다. 시간이 없으면 이것부터 봐 주세요.", None),
             ("Agent 1은 한 메일의 모든 줄이 승인돼야 그 메일을 점수에 넣습니다. 제외한 사례는 점수에서 빠지고 표본 수도 줄어듭니다.", None), ("", None),
             ("작성 예시", None), ("ID", "검수 결과 / 의견"), ("SUP-00", "수정 / 두 항목을 함께 고르는 답도 정답으로 인정"), ("", None), ("검수자 이름", ""), ("검수한 날짜", "")]
    for r in guide:
        ws.append(r)
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 34, 90
    for r in ws.iter_rows():
        for c in r:
            c.font = Font(name=FONT, size=11)
    ws["A1"].font, ws["A8"].font = Font(name=FONT, size=16, bold=True), Font(name=FONT, size=11, bold=True)
    for c in ("B12", "B13"):
        ws[c].fill, ws[c].border = EDIT, LINE
    for c in ("A9", "B9", "A10", "B10"):
        ws[c].border = LINE
    sheet(book, "공통 기준", ["ID", "기준", "초안", "먼저 볼 점", "검수 결과", "수정 의견"], [8, 22, 70, 48, 12, 40], COMMON, (4, 5), "모든 사례에 적용하는 채점 기준입니다.")
    sheet(book, "Supervisor", ["ID", "먼저 볼 점", "고객 요청 원문", "지금까지의 상황", "고를 수 있는 행동", "정답 초안", "함께 인정할 답", "고르면 안 되는 항목", "정답의 근거", "검수 결과", "수정 의견"],
          [9, 26, 48, 44, 16, 32, 28, 26, 38, 12, 34], supervisor_rows(), (9, 10), "이 상황에서 Supervisor가 다음에 무엇을 골라야 하는지 확인해 주세요.")
    ws = sheet(book, "Agent 1", ["ID", "먼저 볼 점", "메일 원문", "구분", "항목", "인정할 의도", "필수 여부", "검수 결과", "수정 의견"], [18, 34, 64, 18, 32, 30, 10, 12, 36],
               agent1_rows(), (7, 8), "메일에서 어떤 요청과 질문을 뽑아야 하는지 확인해 주세요.")
    groups = defaultdict(list)
    for r in range(3, ws.max_row + 1):
        groups[ws.cell(r, 1).value].append(r)
    for rows in groups.values():                          # 메일 원문은 한 번만 크게 보여 준다
        need = 14 * lines(ws.cell(rows[0], 3).value, 64) + 10
        other = [max(20, 14 * max(lines(ws.cell(r, c).value, w) for c, w in ((2, 34), (4, 18), (5, 32), (6, 30))) + 6) for r in rows]
        for r, h in zip(rows, other):
            ws.row_dimensions[r].height = min(400, h * max(1, need / sum(other)))
        if len(rows) > 1:
            ws.merge_cells(start_row=rows[0], end_row=rows[-1], start_column=3, end_column=3)
    sheet(book, "자동·사람 채점 범위", ["대상", "자동으로 계산", "사람이 확인"], [22, 70, 70], SCOPE, (), "발표자료에는 이 구분을 함께 적습니다.")
    book.save(path)


LABEL = {"in_scope": "계약에 포함", "out_of_scope": "계약 밖", "approved_change": "이미 승인된 변경", "unclear": "판단 보류"}
COMMON2 = [   # 2026-12-25 사용자가 문답으로 정했다. 2번은 아직 실행하지 않았으므로 모두 모델 출력보다 먼저다
    ("D-01", "Agent 2 성공", "한 메일의 모든 요청을 맞게 판정하면 성공.", "하나라도 틀리면 실패"),
    ("D-02", "Agent 2 근거", "계약에 포함, 이미 승인된 변경은 맞는 조항을 하나 이상 대야 성공. 계약 밖은 근거가 어색해도 성공이고 근거 일치율만 따로 적는다.", "계약 밖은 관련 조항이 검색되지 않을 수 있다"),
    ("D-03", "Agent 2 큰 사고", "유료 일을 무상으로 판정, 무상 일을 유료로 판정, 이미 합의한 변경을 못 찾음, 분명한데 판단 보류. 건수만 적는다.", "네 가지 모두 선택"),
    ("D-04", "Agent 3 성공", "필수 작업이 모두 있고, 빼라고 한 작업과 무상 수정이 없고, 같은 작업을 두 번 계산하지 않고, 요청마다 산정이 있으면 성공.", "이름만 같고 내용이 다르면 중복이 아님"),
    ("D-05", "모바일 앱 필수 작업", "화면, 서버 연결, 기존 로그인 연결, 테스트, 배포 준비.", "앱이 들어간 5건에 똑같이 적용"),
    ("D-06", "Agent 3 근거", "과거 작업과의 차이를 설명하면 적절, 숫자만 가져오면 일부 적절. 과거 작업이 없으면 가정과 계산을 밝히면 적절. 쓸 수 있는 과거 작업을 무시하면 일부 적절.", "성공 여부와 따로 적는다"),
    ("D-07", "공수 편차", "같은 모델을 세 번 돌린 시간의 차이를 숫자로만 표시한다. 정답 공수가 없어 맞고 틀림은 계산하지 않는다.", "불안정 기준은 두지 않음"),
]


def confirm2(path, day):
    """Agent 2, Agent 3 검수표. 사용자가 문답으로 정한 내용을 Claude가 옮겨 적는다."""
    from .roles import AGENT2, AGENT3
    gold, pool, book = answers(), {e["case_id"]: e["agent1_input"]["message_text"] for e, _ in load()}, Workbook()
    ws = book.active
    ws.title = "안내"
    for r in [("정답 검수표 2차: Agent 2 10건, Agent 3 10건", None), ("", None), ("사용자가 문답으로 정한 내용을 옮겨 적은 확정본입니다. 2번을 실행하기 전에 정했고 모델 출력은 없습니다.", None),
              ("필수 작업은 단어로 찾은 뒤 원문과 대조합니다. 공수의 맞고 틀림은 계산하지 않습니다.", None), ("", None),
              ("결정", "사용자(정답과 기준 결정), Claude(표 작성)"), ("날짜", day)]:
        ws.append(r)
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 24, 70
    for r in ws.iter_rows():
        for c in r:
            c.font = Font(name=FONT, size=11)
    ws["A1"].font = Font(name=FONT, size=16, bold=True)
    sheet(book, "공통 기준", ["ID", "기준", "내용", "참고", "검수 결과"], [8, 24, 84, 44, 12], [[*r, "승인"] for r in COMMON2], (4,), "모든 사례에 적용하는 채점 기준입니다.")
    rows = [[s["id"], " ".join((s.get("message") or pool[s["case"]]).split()), i["text"], " 또는 ".join(LABEL[x] for x in g["label"]),
             ", ".join(g["codes"]) + ("" if "out_of_scope" not in g["label"] else " (참고)"), g.get("note", ""), "승인"]
            for s in AGENT2 for i in s["items"] for g in [gold["agent2"][s["id"]][i["key"]]]]
    sheet(book, "Agent 2", ["ID", "고객 요청 원문", "판정할 항목", "정답", "근거 조항", "의견", "검수 결과"], [20, 70, 36, 22, 24, 34, 12], rows, (6,), "각 요청이 계약에 들어 있는지에 대한 정답입니다.")
    clean = lambda xs: "\n".join("· " + x.replace("|", ", ").replace(".*", " ") for x in xs) or "없음"
    rows = [[s["id"], " ".join((s.get("message") or pool[s["case"]]).split()), clean(g["required"]), clean([x for x in g["forbidden"] if x not in g.get("free", [])]),
             clean(g.get("free", [])), clean(g["shared"]), "승인"] for s in AGENT3 for g in [gold["agent3"][s["id"]]]]
    sheet(book, "Agent 3", ["ID", "고객 요청 원문", "꼭 필요한 작업", "빼라고 한 작업", "무상 수정이라 넣으면 안 되는 작업", "두 번 계산하면 안 되는 작업", "검수 결과"], [10, 70, 28, 28, 24, 36, 12], rows, (6,),
          "공수에 들어가야 하는 작업과 들어가면 안 되는 작업입니다. 시간의 정답은 두지 않습니다.")
    book.save(path)


def build3(path):
    """호출 한도 검수표. 과거 작업 조회에서 찾아야 할 작업의 초안이며 검수 결과는 비워 둔다. 모델 출력은 없다."""
    from .roles import AGENT3
    from .runner import HERE
    import json
    gold, pool, book = answers()["activity"], {e["case_id"]: e["agent1_input"]["message_text"] for e, _ in load()}, Workbook()
    done = {i["key"]: i for i in json.loads((HERE / "activity.json").read_text())["issues"]}
    show = lambda keys: "\n".join(f"· {k} {done[k]['title']}" + (f" ({done[k]['time_spent_hours']}시간)" if done[k].get("time_spent_hours") else "") for k in keys) or "없음"
    ws = book.active
    ws.title = "안내"
    for r in [("정답 검수표 3차: 호출 한도(과거 작업 조회 10건)",), ("",), ("3번을 실행하기 전에 만든 초안입니다. 모델 출력은 없습니다. 노란 칸에 승인, 수정, 제외 중 하나를 골라 주세요.",),
              ("전체 호출 한도는 끝까지 처리했는지만 보고, Agent 2 단계 한도는 이미 승인하신 2차 정답으로 채점합니다.",)]:
        ws.append(r)
    ws.column_dimensions["A"].width = 100
    for r in ws.iter_rows():
        r[0].font = Font(name=FONT, size=11)
    ws["A1"].font = Font(name=FONT, size=16, bold=True)
    rows = [[s["id"], " ".join((s.get("message") or pool[s["case"]]).split()), show(gold["cases"][s["id"]]), show(gold["misleading"].get(s["id"], [])), None, None] for s in AGENT3]
    sheet(book, "과거 작업 조회", ["ID", "고객 요청 원문", "찾아야 할 비슷한 작업", "비슷해 보이지만 쓰면 안 되는 작업", "검수 결과", "의견"], [10, 70, 48, 40, 12, 34], rows, (4, 5),
          "공수를 추정할 때 참고할 과거 작업입니다. 한도를 줄였을 때 이 작업을 얼마나 찾는지 봅니다.")
    book.save(path)


GATE_ACTION = {"ASK": "질문", "ASSUME": "가정을 적고 진행", "INVESTIGATE": "자료 조사", "IGNORE": "넘어감", "RESOLVE": "원문으로 해결", "DEFER": "보류", "SAME": "같은 질문으로 묶기"}
KIND = {"customer": "고객이 정할 것", "pending": "고객이 협의 중", "technical": "개발팀이 정할 것", "answered": "이미 답한 것", "duplicate": "같은 내용"}
ASKED, ADDED = "승인", None                                # 문답으로 정한 기준은 승인, Claude가 덧붙인 기준은 비워 두고 확인을 받는다
COMMON4 = [
    ("G-A", "고객이 정할 내용 8가지", "묻거나, 가정을 적고 진행하면 정답. 보류만 하거나 말없이 넘기면 오답.", "사용자 문답", ASKED),
    ("G-B", "개발팀이 정할 내용, 현재 로그인 구조", "고객에게 물으면 오답.", "사용자 문답", ASKED),
    ("G-C", "고객이 협의 중이라고 한 내용", "묻거나 보류하면 정답. 임의로 정하면 오답.", "사용자 문답", ASKED),
    ("G-D", "Gate 큰 사고", "협의 중인 것을 임의로 결정, 필요한 내용을 말없이 무시, 이미 답한 내용을 다시 질문, 같은 내용을 두 번 질문. 건수만 적는다.", "사용자 문답", ASKED),
    ("W-A", "질문 작성 성공", "주제가 맞고, 물음이 하나고, 내부 용어가 없고, 쉬운 말이고, 선택지가 겹치거나 빠지지 않고, 이미 답한 내용을 묻지 않아야 성공. 답에 따라 달라지는 점 안내는 참고로만 적는다.", "사용자 문답", ASKED),
    ("W-B", "질문 품질 평가", "모델 이름을 가리고 Claude가 먼저 판독하고, 애매한 것만 사용자가 정한다.", "사용자 문답", ASKED),
    ("G-E", "Gate 성공 단위", "요청 하나에 든 판단 2개를 모두 맞혀야 성공. 맞은 판단 수도 함께 적는다.", "Claude 제안. Agent 2와 같은 방식", ADDED),
    ("G-G", "개발팀이 정할 내용의 보류", "가정, 자료 조사, 넘어감은 정답이고 보류만 하면 오답. 고객이 정할 내용과 같은 기준이다.", "Claude 제안", ADDED),
    ("G-F", "같은 내용 두 개(G-09)", "앱 사용자와 배포 대상 중 어느 쪽으로 물어도 정답. 둘 다 물으면 오답.", "Claude 제안", ADDED),
    ("W-C", "모델 문장이 버려진 경우", "운영 검사가 모델 문장을 버리고 기본 문장으로 바꾸면 실패. 화면의 문장이 모델이 쓴 것이 아니기 때문이다.", "Claude 제안", ADDED),
    ("W-D", "선택지가 없는 질문", "직접 입력하는 질문으로 보고 선택지 기준은 통과.", "Claude 제안", ADDED),
]


def build4(path, day=None):
    """Gate, 질문 작성 검수표. day를 주면 덧붙인 기준까지 승인된 확정본을 만든다. 모델 출력은 없다."""
    from .roles import GATE, WRITER
    gold, pool, book = answers(), {e["case_id"]: e["agent1_input"]["message_text"] for e, _ in load()}, Workbook()
    ws = book.active
    ws.title = "안내"
    for text in ("정답 검수표 4차: Gate 12건, 질문 작성 10건", "", "4번을 실행하기 전에 만들었고 모델 출력은 없습니다.",
                 f"사용자가 {day}에 모두 승인한 확정본입니다." if day else "문답으로 정하신 내용은 승인으로 적었습니다. 공통 기준에서 검수 결과가 빈 5줄은 Claude가 덧붙인 기준이라 확인이 필요합니다.",
                 "결정: 사용자, 작성: Claude"):
        ws.append([text])
    ws.column_dimensions["A"].width = 110
    for r in ws.iter_rows():
        r[0].font = Font(name=FONT, size=11)
    ws["A1"].font = Font(name=FONT, size=16, bold=True)
    sheet(book, "공통 기준", ["ID", "기준", "내용", "정한 방법", "검수 결과"], [8, 30, 84, 34, 12], [[*r[:4], ASKED if day else r[4]] for r in COMMON4], (4,), "모든 사례에 적용하는 채점 기준입니다.")
    text = lambda s: " ".join((s.get("message") or pool[s["case"]]).split())
    rows = []
    for s in GATE:
        g = gold["gate"][s["id"]]
        for n in s["impacts"][0]["info"]:
            rows.append([s["id"], text(s), n["missing"], KIND[g["kind"][n["slot"]]], ", ".join(GATE_ACTION[a] for a in g["actions"][n["slot"]]), g["rationale"], ASKED])
    sheet(book, "Gate", ["ID", "고객 요청 원문", "판단할 내용", "구분", "정답으로 인정할 판단", "이유", "검수 결과"], [9, 66, 36, 18, 34, 46, 12], rows, (6,), "부족한 정보마다 고객에게 물을지, 묻지 않고 진행할지에 대한 정답입니다.")
    rows = [[s["id"], text(s), " / ".join(s["gate_script"].values()), gold["writer"]["cases"][s["id"]]["topic"].replace("|", ", "), ASKED] for s in WRITER]
    sheet(book, "질문 작성", ["ID", "고객 요청 원문", "물어야 할 내용", "주제 확인 단어", "검수 결과"], [9, 70, 46, 34, 12], rows, (4,), "모델은 '물어야 할 내용'을 고객에게 보낼 질문으로 씁니다.")
    book.save(path)


def confirm(path, day):
    """사용자가 문답으로 정한 내용을 검수표에 옮긴다. 결정은 사용자가, 작성은 Claude가 했다고 표에 남긴다."""
    build(path)
    book = load_workbook(path)
    for title, col in (("공통 기준", 5), ("Supervisor", 10), ("Agent 1", 8)):
        for r in range(3, book[title].max_row + 1):
            sid, name = book[title].cell(r, 1).value, book[title].cell(r, 5).value
            book[title].cell(r, col).value = "승인"
            book[title].cell(r, col + 1).value = DECIDED.get(sid) or DECIDED.get((sid, name)) or ("C-03에 따라 추가" if name == "비용·일정 문의" else None)
    ws = book["안내"]
    ws["A4"], ws["A5"] = "사용자가 문답으로 정한 내용을 옮겨 적은 확정본입니다. 바꾼 내용과 결정 이유는 의견 칸에 있습니다.", "'먼저 볼 점'은 결정 전에 여쭌 내용이고, 답은 같은 줄의 의견 칸에 있습니다."
    ws["B12"], ws["B13"] = "사용자(정답과 기준 결정), Claude(표 작성)", day
    book.save(path)


def approved_ids(path):
    """사람이 승인한 사례만 돌려준다. 공통 기준이 모두 승인되지 않았으면 점수를 내지 않는다."""
    book, out = load_workbook(path), {}
    if any(r[4] != "승인" for r in book["공통 기준"].iter_rows(min_row=3, values_only=True)):
        return {}
    for title, role, col in (("Supervisor", "supervisor", 9), ("Agent 1", "agent1", 7), ("Agent 2", "agent2", 6), ("Agent 3", "agent3", 6),
                              ("Gate", "gate", 6), ("질문 작성", "writer", 4)):
        if title not in book.sheetnames:
            continue
        seen = defaultdict(list)
        for r in book[title].iter_rows(min_row=3, values_only=True):
            seen[r[0]].append(r[col])
        out[role] = {k for k, v in seen.items() if all(x == "승인" for x in v)}
    return out


if __name__ == "__main__":
    build(sys.argv[1])

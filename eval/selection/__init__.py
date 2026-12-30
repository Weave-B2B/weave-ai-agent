"""모델·호출 한도 평가.

프롬프트 버전은 모듈을 불러올 때 환경변수, .env, 코드 기본값 순으로 정해진다. 개인 .env에 남은 옛 버전으로 평가하지 않도록
배포 설정과 같은 버전을 먼저 넣는다. 코드 기본값이 바뀌면 safety.require_current_prompts가 실행 전에 멈춘다.
"""
import os

os.environ.update(AGENT1_PROMPT_VERSION="a1-draft-v6", AGENT2_PROMPT_VERSION="a2-v7")

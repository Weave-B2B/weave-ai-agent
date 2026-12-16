"""Run inside the API container. No real mail, external model or secret output."""
import sys

from app.agents.mail_dlp import MailHold
from app.core.config import settings
from app.integrations.mail_ner import NerUnavailable, detect
from app.llm.mail_responses import MODEL, project_terms


def check(project_id, cfg):
    if not cfg.dlp_enabled:
        return ["DLP_OFF"]
    issues = []
    try:
        project_terms(project_id, cfg)
    except MailHold:
        issues.append("PROJECT_POLICY_REQUIRED")
    if (cfg.llm_provider != "openai" or (cfg.mail_intent_model or cfg.llm_model) != MODEL
            or not cfg.llm_api_key):
        issues.append("DESTINATION_DENIED")
    try:
        detect("합성 테스트 요청입니다.", folder=cfg.dlp_ner_tls_dir)
    except NerUnavailable:
        issues.append("NER_UNAVAILABLE")
    return issues


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("python -m app.mail_dlp_check PROJECT_UUID")
    issues = check(sys.argv[1], settings)
    print(" ".join(issues) if issues else "POLICY_MODEL_CONFIG_AND_NER_OK")
    sys.exit(int(bool(issues)))

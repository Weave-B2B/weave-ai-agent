import contextvars
from concurrent.futures import ThreadPoolExecutor

from app.agents.masking_report import capture, hold
from app.agents.mail_dlp import mask_mail


def test_parallel_fields_and_isolation():
    with capture() as first:
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(contextvars.copy_context().run, mask_mail, "", text, [], lambda _: [],
                                6000, analysis=True) for text in ("a@example.test", "a@example.test", "010-1234-5678")]
            for job in jobs:
                job.result()
        with capture() as second:
            hold()
    assert second.summary() == {"status": "HELD"}
    assert first.summary()["counts"] == {"EMAIL": 1, "PHONE": 1}


def test_off_clear_and_missing_are_distinct():
    with capture(False) as off:
        assert off.summary() == {"status": "OFF"}
    with capture() as current:
        assert current.summary() is None
        mask_mail("", "검색 요청 [EMAIL]", [], lambda _: [], 6000, analysis=True)
        assert current.summary()["status"] == "CLEAR"

"""Synthetic DOC_REVIEW input checks. No backend or model calls."""
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from app.core.config import settings
from app.services import doc_review_job as job


def _request(review_id, path_id):
    return job.DocReviewJobInput(
        document_review_id=review_id, project_id=str(uuid4()),
        source_path=f"/internal/v1/document-reviews/{path_id}/source",
        documents=[{"pageCount": 1}],
    )


class TestReviewSourcePath(TestCase):
    def _reject(self, req, enabled):
        from app.llm import factory

        with patch.object(settings, "dlp_pdf_enabled", enabled), \
                patch.object(job, "fetch_source") as fetch, \
                patch.object(factory, "build_llm") as build:
            with self.assertRaises(ValueError) as caught:
                job.run(req)
            self.assertEqual(str(caught.exception), "source_path가 올바르지 않습니다.")
            fetch.assert_not_called()
            build.assert_not_called()

    def test_different_review_before_fetch_on(self):
        self._reject(_request(str(uuid4()), str(uuid4())), True)

    def test_different_review_before_fetch_off(self):
        self._reject(_request(str(uuid4()), str(uuid4())), False)

    def test_empty_or_malformed_review_id(self):
        for value in ("", "review 2", "review/section"):
            with self.subTest(value=value):
                self._reject(_request(value, value), True)

    def test_noncanonical_path(self):
        review = str(uuid4())
        req = _request(review, review)
        req.source_path += "/"
        self._reject(req, True)

    def test_valid_request_reaches_fetch_once(self):
        from app.llm import factory

        review = str(uuid4())
        req = _request(review, review)
        stop = job.DocReviewSourceError("synthetic stop", retryable=False)
        with patch.object(job, "fetch_source", side_effect=stop) as fetch, \
                patch.object(factory, "build_llm") as build:
            with self.assertRaises(job.DocReviewSourceError) as caught:
                job.run(req)
            self.assertIs(caught.exception, stop)
            fetch.assert_called_once_with(req.source_path)
            build.assert_not_called()

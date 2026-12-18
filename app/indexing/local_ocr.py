"""Offline page reader. Never falls back to an external image provider."""
import subprocess


class OcrReviewRequired(Exception):
    def __init__(self, page):
        self.page = page
        super().__init__(f"OCR review required on page {page}")


def read_page(image: bytes, page: int) -> str:
    try:
        result = subprocess.run(["tesseract", "stdin", "stdout", "-l", "kor+eng"],
                                input=image, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=20, check=True)
        text = result.stdout.decode().strip()
        if not text or result.stderr and b"Failed loading language" in result.stderr:
            raise ValueError
        return text
    except (OSError, ValueError, subprocess.SubprocessError):
        raise OcrReviewRequired(page) from None

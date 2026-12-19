"""Strict mTLS client. The deployment provides a CA scoped to the NER service."""
import http.client
import json
from pathlib import Path
import secrets
import ssl

REV = "262f0b3bdc1d5d2fed0e171ec26a6e985a034870"
HOST = "zipper-ner.weave-dev-ner.svc"
LABELS = {"PERSON", "ADDRESS", "ORGANIZATION"}


class NerUnavailable(Exception):
    pass


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def validate(raw, nonce, text):
    data = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    if (type(data) is not dict or set(data) != {"id", "revision", "spans"}
            or data["id"] != nonce or data["revision"] != REV
            or type(data["spans"]) is not list or len(data["spans"]) > 1024):
        raise ValueError
    result = []
    end = 0
    for row in data["spans"]:
        if type(row) is not list or len(row) != 3:
            raise ValueError
        a, b, label = row
        if (type(a) is not int or type(b) is not int or not end <= a < b <= len(text)
                or type(label) is not str or label not in LABELS or not text[a:b].strip()):
            raise ValueError
        end = b
        result.append((a, b, label))
    return result


def detect(text, *, folder, timeout=2.0):
    phase = "DLP_INPUT_LIMIT"
    try:
        if not 1 <= len(text) <= 6000 or not text.strip() or "\x00" in text:
            raise ValueError
        tls = Path(folder)
        phase = "DLP_NER_TLS"
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_verify_locations(cafile=str(tls / "ca.crt"))
        ctx.load_cert_chain(str(tls / "tls.crt"), str(tls / "tls.key"))
        phase = "DLP_INPUT_LIMIT"
        nonce = secrets.token_hex(16)
        raw = json.dumps({"id": nonce, "text": text}, ensure_ascii=False).encode()
        if len(raw) > 32768:
            raise ValueError
        phase = "DLP_NER_RESPONSE"
        conn = http.client.HTTPSConnection(HOST, 8080, context=ctx, timeout=timeout)
        try:
            conn.request("POST", "/v1/entities", raw, {"Content-Type": "application/json",
                                                      "Connection": "close"})
            res = conn.getresponse()
            if (res.status != 200 or res.getheader("Content-Type") != "application/json"
                    or res.getheader("Content-Encoding") or res.getheader("Transfer-Encoding")):
                raise ValueError
            expected = int(res.getheader("Content-Length", "-1"))
            if not 0 < expected <= 65536:
                raise ValueError
            response = res.read(expected)
            if len(response) != expected:
                raise ValueError
            return validate(response, nonce, text)
        finally:
            conn.close()
    except Exception as exc:
        error = NerUnavailable("NER_UNAVAILABLE")
        if isinstance(exc, ssl.SSLError) or phase == "DLP_NER_TLS":
            error.reason = "DLP_NER_TLS"
        elif isinstance(exc, TimeoutError):
            error.reason = "DLP_NER_TIMEOUT"
        elif isinstance(exc, OSError):
            error.reason = "DLP_NER_CONNECTION"
        else:
            error.reason = phase
        raise error from None

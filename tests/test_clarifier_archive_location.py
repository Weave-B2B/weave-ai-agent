"""External evaluation archives are opt-in and retain their integrity checks."""

import hashlib
import json

from eval.clarifier.weave_candidate import verify_blind_manifest_only


def test_unconfigured_archive_does_not_inspect_current_directory(tmp_path, monkeypatch):
    (tmp_path / "manifest.json").write_text("invalid manifest", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert verify_blind_manifest_only() == {"present": False, "path": None}


def test_explicit_missing_archive_remains_unavailable(tmp_path):
    archive = tmp_path / "missing"

    assert verify_blind_manifest_only(archive) == {
        "present": False,
        "path": str(archive),
    }


def test_explicit_archive_checksums_detect_modified_artifact(tmp_path):
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}", encoding="utf-8")
    checksum = hashlib.sha256(artifact.read_bytes()).hexdigest()
    (tmp_path / "manifest.json").write_text(
        json.dumps({
            "version": "test-archive",
            "blind_count": 40,
            "files_sha256": {"artifact.json": checksum},
        }),
        encoding="utf-8",
    )

    report = verify_blind_manifest_only(tmp_path)
    assert report["present"] is True
    assert report["blind_count"] == 40
    assert report["files_sha256_ok"] is True
    assert report["raw_contents_opened"] is False

    artifact.write_text('{"modified": true}', encoding="utf-8")
    assert verify_blind_manifest_only(tmp_path)["files_sha256_ok"] is False

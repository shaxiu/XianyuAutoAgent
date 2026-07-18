import gzip
import json

from ops.xianyu_maintenance import archive_log, atomic_write_json, sha256_file


def test_archive_log_compresses_and_truncates(tmp_path):
    source = tmp_path / "service.log"
    archive_dir = tmp_path / "archive"
    payload = ("line one\nline two\n" * 100).encode("utf-8")
    source.write_bytes(payload)

    result = archive_log(source, archive_dir=archive_dir, threshold=1)

    assert result is not None
    assert source.read_bytes() == b""
    archives = list(archive_dir.glob("service.log.*.gz"))
    assert len(archives) == 1
    with gzip.open(archives[0], "rb") as handle:
        assert handle.read() == payload


def test_atomic_json_and_sha256(tmp_path):
    target = tmp_path / "state.json"
    atomic_write_json(target, {"ok": True, "count": 2})

    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True, "count": 2}
    assert len(sha256_file(target)) == 64

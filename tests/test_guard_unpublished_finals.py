import pytest

from scripts.guard_unpublished_finals import ARCHIVE, _unpublished_paths, protect


def test_published_language_does_not_release_other_language_or_draft():
    finals = [
        ("aa-bb", "ru", "ru.mp4", None),
        ("aa-bb", "en", "en.mp4", "en.telegram.mp4"),
        ("cc-dd", "ru", "draft.mp4", None),
        ("guest", "ru", "outside.mp4", None),
    ]
    jobs = [
        ("AABB", "RU", "published", "done.mp4"),
        ("aa-bb", "en", "scheduled", "scheduled.mp4"),
        ("cc-dd", "ru", "failed", "retry.mp4"),
        ("guest", "ru", "draft", "other.mp4"),
        (None, "en", "draft", "unknown.mp4"),
    ]
    assert set(_unpublished_paths(finals, jobs, {"aabb", "ccdd"})) == {
        "en.mp4", "en.telegram.mp4", "scheduled.mp4", "draft.mp4", "retry.mp4",
    }


def test_recover_after_folder_cleanup_without_copy_or_overwrite(tmp_path):
    path = tmp_path / "post_production" / "дубль 1" / "ru.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"first")
    uri = path.as_uri()
    assert protect(tmp_path, uri, apply=False) == "protect"
    assert not (tmp_path / ARCHIVE).exists()
    assert protect(tmp_path, uri, apply=True) == "protect"
    assert protect(tmp_path, uri, apply=True) == "protected"
    assert path.stat().st_nlink == 2
    path.unlink()
    path.parent.rmdir()
    assert protect(tmp_path, uri, apply=True) == "restore"
    assert path.read_bytes() == b"first"
    path.unlink()
    path.write_bytes(b"replacement")
    assert protect(tmp_path, uri, apply=True) == "conflict"
    assert path.read_bytes() == b"replacement"
    assert next((tmp_path / ARCHIVE).rglob("*.mp4")).read_bytes() == b"first"


@pytest.mark.parametrize("uri", ["file://other/tmp/v.mp4", "/etc/test.mp4", "https://example.org/v.mp4",
                                 "artifacts/../outside.mp4", "artifacts/protected_finals/v.mp4", "artifacts/x.txt"])
def test_ignore_outside_and_recursive_entries(tmp_path, uri):
    assert protect(tmp_path / "artifacts", uri, apply=True) == "outside"


def test_reject_symlink_and_empty(tmp_path):
    path = tmp_path / "en.mp4"
    assert protect(tmp_path, str(path), apply=True) == "missing"
    path.touch()
    assert protect(tmp_path, str(path), apply=True) == "unsafe"
    link = tmp_path / "ru.mp4"
    link.symlink_to(path)
    assert protect(tmp_path, str(link), apply=True) == "unsafe"
    path.write_bytes(b"test")
    (tmp_path / ARCHIVE).symlink_to(tmp_path)
    assert protect(tmp_path, str(path), apply=True) == "unsafe"

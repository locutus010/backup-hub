from datetime import date

from protonback.diff import FileStat, archive_dir, compute_diff, scan_source


def test_scan_source_finds_nested_files_skips_symlinks(tmp_path):
    (tmp_path / "a.txt").write_text("aa")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("b")
    (tmp_path / "link.txt").symlink_to(tmp_path / "a.txt")
    result = scan_source(tmp_path)
    assert set(result) == {"a.txt", "sub/b.txt"}
    assert result["a.txt"].size == 2


def test_compute_diff_categories():
    local = {
        "neu.txt": FileStat(1, 1),
        "gleich.txt": FileStat(2, 2),
        "anders.txt": FileStat(3, 99),
    }
    indexed = {
        "gleich.txt": FileStat(2, 2),
        "anders.txt": FileStat(3, 3),
        "weg.txt": FileStat(4, 4),
    }
    d = compute_diff(local, indexed)
    assert d.new == ["neu.txt"]
    assert d.changed == ["anders.txt"]
    assert d.deleted == ["weg.txt"]


def test_compute_diff_empty_index_means_all_new():
    d = compute_diff({"a": FileStat(1, 1), "b": FileStat(2, 2)}, {})
    assert d.new == ["a", "b"]
    assert d.changed == [] and d.deleted == []


def test_archive_dir_format():
    assert archive_dir("/backup/archive/", date(2026, 7, 12)) == "/backup/archive/2026-07-12"

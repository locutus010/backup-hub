import pytest

from protonback import config
from protonback.config import Config, Source


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PROTONBACK_STATE_DIR", str(tmp_path / "state"))


def test_defaults_when_no_file_exists():
    cfg = config.load()
    assert cfg.remote_root == "/my-files/backup/nas"
    assert cfg.archive_root == "/my-files/backup/archive"
    assert cfg.archive_keep_days == 90
    assert cfg.sources == []


def test_save_and_load_roundtrip():
    cfg = Config(
        remote_root="/my-files/b/nas",
        archive_root="/my-files/b/archiv",
        archive_keep_days=30,
        schedule="*-*-* 02:00:00",
        sources=[Source("fotos", "/mnt/nas/fotos", "fotos", require_mount=False)],
    )
    config.save(cfg)
    loaded = config.load()
    assert loaded == cfg


def test_save_rejects_duplicate_source_names():
    cfg = Config(sources=[
        Source("a", "/x", "a"),
        Source("a", "/y", "b"),
    ])
    with pytest.raises(ValueError):
        config.save(cfg)


def test_save_rejects_incomplete_source():
    cfg = Config(sources=[Source("", "/x", "a")])
    with pytest.raises(ValueError):
        config.save(cfg)


def test_env_override_wins():
    assert str(config.config_dir()).endswith("cfg")
    assert str(config.state_dir()).endswith("state")


@pytest.mark.parametrize("cfg, text", [
    (Config(remote_root="/backup/nas"), "unter /my-files/"),
    (Config(archive_keep_days=-1), "negativ"),
    (Config(sources=[Source("a", "/x", "fotos"), Source("b", "/y", "fotos/2026")]), "überschneiden"),
    (Config(remote_root="/my-files/b", archive_root="/my-files/b/fotos/archiv",
            sources=[Source("a", "/x", "fotos")]), "überschneiden"),
])
def test_validate_rejects_dangerous_config(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)

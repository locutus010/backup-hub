import pytest

from protonback import config
from protonback.config import Config, Source, SyncPair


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


def sync(name="s", local="/mnt/s", remote="/my-files/S"):
    return SyncPair(name, local, remote)


def test_sync_pairs_roundtrip():
    cfg = Config(sync=[SyncPair("doku", "/mnt/nas/doku", "/my-files/Doku", require_mount=False)], sync_schedule="*:0/30")
    config.save(cfg)
    assert config.load() == cfg
    assert Config().sync_schedule == "hourly"


@pytest.mark.parametrize("cfg, text", [
    (Config(sync=[sync(remote="/Dokumente")]), "unter /my-files/"),
    (Config(sync=[sync(remote="/my-files/")]), "unter /my-files/"),
    (Config(sync=[sync(remote="/my-files/a/../b")]), "unter /my-files/"),
    (Config(sync=[sync(remote="/my-files/backup/nas/x/y")], sources=[Source("q", "/q", "x")]), "überschneiden"),
    (Config(sync=[sync(remote="/my-files/backup")]), "überschneiden"),
    (Config(sync=[sync("a"), sync("b", local="/mnt/b", remote="/my-files/S/T")]), "überschneiden"),
    (Config(sync=[sync("a"), sync("b", local="/mnt//s/tief/", remote="/my-files/B")]), "überschneiden"),
    (Config(sync=[sync("a"), sync("a", local="/mnt/b", remote="/my-files/B")]), "eindeutig"),
    (Config(sync=[sync(local="")]), "unvollständig"),
    (Config(sync=[sync(local="relativ/pfad")]), "absolut"),
])
def test_validate_rejects_dangerous_sync(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)


def test_validate_allows_backup_of_a_synced_folder():
    config.validate(Config(sources=[Source("q", "/mnt/s", "q")], sync=[sync()]))

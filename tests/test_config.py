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


def test_old_config_loads_as_manual_jobs():
    config.config_dir().mkdir(parents=True)
    config.config_path().write_text('''
[general]
schedule = "*-*-* 02:00:00"
archive_keep_days = 30
[[sources]]
name = "fotos"
local_path = "/mnt/nas/fotos"
remote_path = "fotos"
[[sync]]
name = "fotos"
local_path = "/mnt/nas/doku"
remote_path = "/my-files/Doku"
''')
    source, pair = config.load().jobs
    assert (source.schedule, source.keep_days, source.paused) == ("manual", 30, False)
    assert pair.schedule == "manual"
    assert len(source.id) == 8 and source.id != pair.id
    assert [j.id for j in config.load().jobs] == [source.id, pair.id]


def test_jobs_roundtrip_with_ids():
    source = Source("a", "/x", "a", id="0123abcd", schedule="daily 03:00", paused=True, keep_days=7)
    pair = SyncPair("b", "/y", "/my-files/B", id="ffff0000", schedule="hourly")
    config.save(Config(sources=[source], sync=[pair]))
    loaded = config.load()
    assert loaded.jobs == [source, pair]
    assert [config.kind(j) for j in loaded.jobs] == ["backup", "sync"]


@pytest.mark.parametrize("cfg, text", [
    (Config(sources=[Source("a", "/x", "a", id="1")], sync=[SyncPair("s", "/s", "/my-files/S", id="1")]), "Kennung"),
    (Config(sources=[Source("a", "/x", "a", schedule="täglich")]), "Zeitplan"),
    (Config(sources=[Source("a", "/x", "a", keep_days=-1)]), "negativ"),
])
def test_invalid_jobs_are_rejected(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)


def test_only_keeps_one_job():
    cfg = Config(archive_root="/my-files/x", sources=[Source("a", "/x", "a"), Source("b", "/y", "b")], sync=[sync()])
    only = cfg.only(cfg.job(cfg.sync[0].id))
    assert (only.sources, only.sync, only.archive_root) == ([], cfg.sync, "/my-files/x")
    assert cfg.only(cfg.sources[1]).jobs == [cfg.sources[1]]
    with pytest.raises(KeyError):
        cfg.job("gibtsnicht")


def test_failed_save_keeps_the_old_file(monkeypatch):
    config.save(Config(sync=[sync()]))

    def broken(*args):
        raise OSError("Platte voll")

    monkeypatch.setattr(config.os, "replace", broken)
    with pytest.raises(OSError):
        config.save(Config())
    assert len(config.load().sync) == 1

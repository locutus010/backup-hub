import pytest

from backup_hub import config, engine, syncer
from backup_hub.config import Config, PhotoJob, Roots, Source, SyncPair


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_HUB_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("BACKUP_HUB_STATE_DIR", str(tmp_path / "state"))


def test_defaults_when_no_file_exists():
    cfg = config.load()
    assert cfg.remote_root == "/my-files/backup/nas"
    assert (cfg.archive_root, cfg.deleted_root) == ("/my-files/backup/alte-versionen", "/my-files/backup/geloeschte-versionen")
    assert cfg.sources == []


def test_save_and_load_roundtrip():
    cfg = Config(
        remote_root="/my-files/b/nas",
        archive_root="/my-files/b/archiv",
        deleted_root="/my-files/b/weg",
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
    (Config(sources=[Source("a", "/x", "fotos"), Source("b", "/y", "fotos/2026")]), "überschneiden"),
    (Config(remote_root="/my-files/b", archive_root="/my-files/b/fotos/archiv",
            sources=[Source("a", "/x", "fotos")]), "überschneiden"),
    (Config(remote_root="/my-files/b", deleted_root="/my-files/b/fotos/weg", sources=[Source("a", "/x", "fotos")]), "überschneiden"),
    (Config(deleted_root=Config.archive_root), "überschneiden"),
    (Config(deleted_root="/weg"), "unter /my-files/"),
])
def test_validate_rejects_dangerous_config(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)


def sync(name="s", local="/mnt/s", remote="/my-files/S"):
    return SyncPair(name, local, remote)


def test_sync_pairs_roundtrip():
    cfg = Config(sync=[SyncPair("doku", "/mnt/nas/doku", "/my-files/Doku", require_mount=False)])
    config.save(cfg)
    assert config.load() == cfg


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
    pair = SyncPair("b", "/y", "/my-files/B", id="ffff0000", schedule="hourly", trash_days=7)
    config.save(Config(sources=[source], sync=[pair]))
    loaded = config.load()
    assert loaded.jobs == [source, pair]
    assert [config.kind(j) for j in loaded.jobs] == ["backup", "sync"]


def test_own_order_of_jobs_mixes_kinds_and_survives():
    cfg = Config(sources=[Source("a", "/x", "a", id="a"), Source("b", "/y", "b", id="b")],
                 sync=[SyncPair("s", "/s", "/my-files/S", id="s")], order=["s", "weg", "b"])
    assert [j.id for j in cfg.jobs] == ["s", "b", "a"]  # unbekannte zählen nicht, nicht genannte kommen ans Ende
    config.save(cfg)
    assert config.load().order == ["s", "b", "a"]
    assert [j.id for j in config.load().jobs] == ["s", "b", "a"]


def test_order_is_only_stored_once_chosen():
    config.save(Config(sources=[Source("a", "/x", "a")]))
    assert "order" not in config.config_path().read_text()


@pytest.mark.parametrize("cfg, text", [
    (Config(sources=[Source("a", "/x", "a", id="1")], sync=[SyncPair("s", "/s", "/my-files/S", id="1")]), "Kennung"),
    (Config(sources=[Source("a", "/x", "a", schedule="täglich")]), "Zeitplan"),
    (Config(sources=[Source("a", "/x", "a", keep_days=-1)]), "negativ"),
    (Config(sync=[SyncPair("s", "/s", "/my-files/S", trash_days=-1)]), "NAS-Papierkorb"),
    (Config(sync=[SyncPair("s", "/s", "/my-files/S", trash_days=36501)]), "NAS-Papierkorb"),
])
def test_invalid_jobs_are_rejected(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)


def test_sync_without_trash_setting_keeps_thirty_days():
    """So sieht eine Konfiguration aus der Zeit vor der Einstellung aus."""
    config.save(Config(sync=[SyncPair("s", "/s", "/my-files/S", id="1")]))
    path = config.config_path()
    path.write_text(path.read_text().replace("trash_days = 30\n", ""))
    assert "trash_days" not in path.read_text() and config.load().sync[0].trash_days == 30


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


# --- Zwei Anbieter

def filen(name="f", local="/mnt/f", remote="/Doku"):
    return SyncPair(name, local, remote, cloud="filen")


def test_old_config_keeps_index_and_sync_keys():
    config.config_dir().mkdir(parents=True)
    config.config_path().write_text('''
[general]
remote_root = "/my-files/backup/nas"
[[sources]]
name = "Fotos"
local_path = "/nas/Fotos"
remote_path = "Fotos"
[[sync]]
name = "Doku"
local_path = "/nas/Doku"
remote_path = "/my-files/Doku"
''')
    cfg = config.load()
    config.validate(cfg)
    assert [job.cloud for job in cfg.jobs] == ["proton", "proton"]
    assert engine.index_key(cfg, cfg.sources[0]) == engine.cloud_root(cfg, cfg.sources[0]) == "/my-files/backup/nas/Fotos"
    assert syncer.pair_key(cfg.sync[0]) == "/nas/Doku|/my-files/Doku"


def test_filen_roundtrip_and_defaults():
    assert Config().roots("filen") == Roots("/backup/nas", "/backup/alte-versionen", "/backup/geloeschte-versionen")
    assert Config().roots("proton") == Roots("/my-files/backup/nas", "/my-files/backup/alte-versionen", "/my-files/backup/geloeschte-versionen")
    cfg = Config(filen=Roots("/b", "/a", "/w"), sources=[Source("q", "/q", "q", cloud="filen")], sync=[filen()])
    config.save(cfg)
    assert config.load() == cfg


@pytest.mark.parametrize("before, archive, deleted", [
    ("archive", "alte-versionen", "geloeschte-versionen"),  # die Vorgabe bis 0.9.1
    ("Archiv", "Archiv", "geloeschte-versionen"),  # selbst gewählt, bleibt
    ("alte-versionen", "alte-versionen", "geloeschte-versionen"),
])
def test_settings_from_before_the_split_move_along(before, archive, deleted):
    config.config_dir().mkdir(parents=True)
    config.config_path().write_text(f'''
[general]
remote_root = "/my-files/backup"
archive_root = "/my-files/backup/{before}"
[filen]
remote_root = "/backup"
archive_root = "/backup/{before}"
''')
    cfg = config.load()
    assert cfg.roots("proton") == Roots("/my-files/backup", f"/my-files/backup/{archive}", f"/my-files/backup/{deleted}")
    assert cfg.roots("filen") == Roots("/backup", f"/backup/{archive}", f"/backup/{deleted}")
    config.save(cfg)
    assert config.load() == cfg


def test_former_default_can_still_be_chosen():
    cfg = Config(archive_root="/my-files/backup/archive")
    config.save(cfg)
    assert config.load() == cfg


def test_same_path_in_both_clouds_never_shares_state():
    """Auch bei Filen kann es einen Ordner namens „my-files“ geben."""
    cfg = Config(filen=Roots("/my-files/backup/nas", "/my-files/backup/alte-versionen", "/my-files/backup/geloeschte-versionen"),
                 sources=[Source("p", "/x", "a"), Source("f", "/y", "a", cloud="filen")],
                 sync=[sync(), filen("t", "/mnt/t", "/my-files/S")])
    config.validate(cfg)
    first, second = cfg.sources
    assert engine.cloud_root(cfg, first) == engine.cloud_root(cfg, second)
    assert engine.index_key(cfg, first) != engine.index_key(cfg, second)
    assert syncer.pair_key(sync()) != syncer.pair_key(filen("s", "/mnt/s", "/my-files/S"))


@pytest.mark.parametrize("cfg, text", [
    (Config(sync=[filen("a", "/a", "/Doku"), filen("b", "/b", "/doku/x")]), "überschneiden"),
    (Config(sync=[filen("a", "/a", "/BACKUP/Alte-Versionen/x")]), "überschneiden"),
    (Config(sync=[filen(remote="/")]), "Cloud-Pfad"),
    (Config(sync=[filen(remote="Doku")]), "Cloud-Pfad"),
    (Config(sync=[filen(remote="/a/../b")]), "Cloud-Pfad"),
    (Config(filen=Roots("backup", "/a", "/w")), "Cloud-Pfad"),
    (Config(filen=Roots("/", "/a", "/w")), "Cloud-Pfad"),
    (Config(sync=[SyncPair("s", "/s", "/S", cloud="dropbox")]), "Cloud"),
])
def test_validate_rejects_dangerous_filen_config(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)


def test_overlap_counts_per_cloud_and_case_only_for_filen():
    config.validate(Config(sync=[sync(), filen(remote="/my-files/S")]))
    config.validate(Config(sync=[sync("a", "/a", "/my-files/Doku"), sync("b", "/b", "/my-files/doku")]))


def test_photo_jobs_roundtrip():
    job = PhotoJob("Handy", "/nas/Fotos/Handy", schedule="daily 04:00", id="f1")
    cfg = Config(photos=[job], sync=[SyncPair("s", "/nas/Fotos-Sync", "/my-files/S")], sources=[Source("b", "/nas/Fotos", "b")])
    config.save(cfg)
    assert config.load() == cfg and config.load().jobs[-1] == job
    assert config.kind(job) == "photos" and cfg.of_kind("photos") == [job]
    only = cfg.only(job)
    assert (only.photos, only.sources, only.sync) == ([job], [], [])


@pytest.mark.parametrize("cfg, text", [
    (Config(photos=[PhotoJob("a", "/x", cloud="filen")]), "geht mit Filen nicht"),
    (Config(photos=[PhotoJob("a", "/x", cloud="disk", schedule="connect")]), "geht mit Festplatte nicht"),
    (Config(photos=[PhotoJob("a", "/x"), PhotoJob("a", "/y")]), "eindeutig"),
    (Config(photos=[PhotoJob("a", "relativ")]), "absoluter"),
    (Config(photos=[PhotoJob("", "/x")]), "unvollständig"),
    (Config(photos=[PhotoJob("a", "/x"), PhotoJob("b", "/x/tief")]), "überschneiden sich"),
    (Config(photos=[PhotoJob("a", "/x/fotos")], sync=[SyncPair("Alles", "/x", "/my-files/S")]), "Sync „Alles“"),
    (Config(photos=[PhotoJob("a", "/x")], sync=[SyncPair("Teil", "/x/tief", "/my-files/S")]), "Sync „Teil“"),
])
def test_invalid_photo_jobs_are_rejected(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)

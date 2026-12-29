"""Vergibt den NAS-Ordnern eines Backups ihren Unterordner im Ziel."""
from __future__ import annotations

import os
from itertools import count

from backup_hub.config import Folder


def entries(path: str) -> set[str]:
    try:
        return set(os.listdir(path))
    except OSError:
        return set()


def arrange(wanted: list[tuple[str, str | None]], old: list[Folder], left: list[Folder], taken: set[str]) -> list[Folder]:
    """wanted: Pfad und bisheriger Name (None = neue Zeile). left: entfernte Ordner. taken: was im Job-Ordner sonst noch liegt.

    Wer schon einen Platz hat oder hatte, bekommt ihn wieder. Nur der Ordner direkt im Job-Ordner darf unter demselben Platz
    auf einen anderen Pfad zeigen, so war es schon mit einem einzigen Ordner.
    """
    paths = [os.path.normpath(path) for path, _ in wanted]
    if not old and len(paths) == 1:
        return [Folder(paths[0])]
    before, gone = ({os.path.normpath(f.path): f.name for f in group if f.path} for group in (old, left))
    base = next((path for path, name in before.items() if not name), None)
    names: list[str | None] = []
    for path, (_, name) in zip(paths, wanted):
        if path in before:
            names.append(before[path])
        elif name == "" and base is not None and base not in paths and "" not in names:
            names.append("")
        else:
            names.append(gone.get(path) if gone.get(path) not in names else None)
    used = {n.casefold() for n in [*names, *(f.name for f in old), *(f.name for f in left), *taken] if n}
    for i, name in enumerate(names):
        if name is None:
            stem = os.path.basename(paths[i]) or "Ordner"
            name = names[i] = next(n for k in count(1) if (n := stem if k == 1 else f"{stem} ({k})").casefold() not in used)
            used.add(name.casefold())
    return [Folder(path, name) for path, name in zip(paths, names)]

"""Zufällige Geschichten für den Foto-Lauf."""
import json
import random
from itertools import count

import pytest

from tests.test_photos import env  # noqa: F401


@pytest.mark.parametrize("seed", range(25))
def test_random_history(env, seed):
    """Egal was passiert: Nach einem Lauf liegt jedes Foto auf dem NAS, und nie verschwindet oder ändert sich dort etwas."""
    rng, serial, lengths = random.Random(seed), 0, count(100)

    def own() -> str:
        return "x" * next(lengths)  # nie so groß wie ein Foto, denn verglichen wird die Größe

    for _ in range(6):
        for _ in range(rng.randint(1, 4)):
            there = json.loads(env.remote.path.read_text()).get("photos", {})
            mine = [*env.files()]
            what = rng.choice(["neu", "neu", "neu", "weg", "geändert", "NAS weg", "NAS geändert", "NAS neu", "Index weg"])
            if what == "neu":
                serial += 1
                name, taken = rng.choice(["a.jpg", "A.JPG", "a (2).jpg", "b.heic"]), f"2026-1{rng.randint(1, 2)}-05T12:00:00.000Z"
                related = []
                if rng.random() < .3:
                    related = [f"v{serial}"]
                    env.remote.photo(f"v{serial}", name.rsplit(".", 1)[0] + ".mov", f"film {serial}", taken, hidden=True)
                env.remote.photo(f"u{serial}", name, rng.choice([f"bild {serial}", "immer gleich"]), taken, related=related,
                                 garbled=rng.choice([0, 0, 1]))
            elif what == "weg" and there:
                env.remote.drop_photo(rng.choice([*there]))
            elif what == "geändert" and (shown := [uid for uid, p in there.items() if not p.get("hidden")]):
                uid = rng.choice(shown)
                env.remote.photo(uid, **there[uid] | {"text": f"anders {rng.random()}"})
            elif what == "NAS weg" and mine:
                (env.nas / rng.choice(mine)).unlink()
            elif what == "NAS geändert" and mine:
                env.write(rng.choice(mine), own())
            elif what == "NAS neu":
                env.write(f"2026/2026-1{rng.randint(1, 2)}/{rng.choice(['a.jpg', 'a (2).jpg', 'x.txt'])}", own())
            elif what == "Index weg":
                env.db.drop_job("f1")
        there = json.loads(env.remote.path.read_text()).get("photos", {})
        related = {uid for p in there.values() if not p.get("hidden") for uid in p.get("related", [])}
        wanted = [p["text"] for uid, p in there.items() if not p.get("hidden") or uid in related]
        before = env.files()
        result = env.run()
        after = env.files()
        assert result.failed <= len(related - there.keys())  # ein verschwundenes Video, das schon da ist, fehlt nicht
        assert before.items() <= after.items()
        assert set(wanted) <= set(after.values())
        assert after.keys() - before.keys() <= {s.relpath for s in env.db.photos("f1").values()}
        assert env.run().new == 0

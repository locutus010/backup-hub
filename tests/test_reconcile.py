import itertools

import pytest

from protonback.reconcile import Action, Base, decide

BASE = Base("alt", "alt")


@pytest.mark.parametrize("local, remote, base, expected", [
    ("neu", None, None, Action.UPLOAD),
    (None, "neu", None, Action.DOWNLOAD),
    ("x", "x", None, Action.RECORD),
    ("x", "y", None, Action.CONFLICT),
    ("alt", "alt", BASE, None),
    ("neu", "alt", BASE, Action.UPLOAD),
    ("alt", "neu", BASE, Action.DOWNLOAD),
    ("neu", "neu", BASE, Action.RECORD),
    ("x", "y", BASE, Action.CONFLICT),
    (None, "alt", BASE, Action.TRASH_REMOTE),
    ("alt", None, BASE, Action.TRASH_LOCAL),
    (None, "neu", BASE, Action.DOWNLOAD),
    ("neu", None, BASE, Action.UPLOAD),
    (None, None, BASE, Action.FORGET),
])
def test_decide(local, remote, base, expected):
    assert decide(local, remote, remote, base) is expected


def test_unknown_checksum_never_counts_as_equal():
    assert decide("x", "", "rev:2", None) is Action.CONFLICT
    assert decide("alt", "", "rev:1", Base("alt", "rev:1")) is None


def test_deletes_only_what_is_unchanged_on_the_other_side():
    for local, remote in itertools.product([None, "alt", "b", "c"], repeat=2):
        for base in (None, BASE):
            action = decide(local, remote, remote, base)
            if action is Action.TRASH_LOCAL:
                assert (local, remote, base) == ("alt", None, BASE)
            if action is Action.TRASH_REMOTE:
                assert (local, remote, base) == (None, "alt", BASE)

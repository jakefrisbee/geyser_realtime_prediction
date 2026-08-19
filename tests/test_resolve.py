"""Geyser ID resolution.

A wrong ID here is the worst failure mode in the system: it does not error, it files
one geyser's eruptions under another's name, and every downstream number stays
plausible. So the matcher's job is as much to *refuse* ambiguous matches as to make
confident ones.
"""

from __future__ import annotations

import argparse
import json

from geyserdash import db
from geyserdash.ingest import cmd_resolve

# Names only; the IDs are invented to exercise the matcher.
CATALOGUE = {
    "geysers": [
        {"id": "2", "name": "Old Faithful"},
        {"id": "21", "name": "Beehive"},
        {"id": "22", "name": "Beehive's Indicator"},
        {"id": "31", "name": "Artemisia"},
        {"id": "41", "name": "Fountain"},
        {"id": "42", "name": "Great Fountain"},
        {"id": "55", "name": "Lion"},
        {"id": "56", "name": "Lioness"},
    ]
}


def run(tmp_path, catalogue=CATALOGUE, capsys=None):
    path = tmp_path / "catalogue.json"
    path.write_text(json.dumps(catalogue))
    conn = db.connect(":memory:")
    db.sync_registry(conn)
    args = argparse.Namespace(file=str(path), api_version="v5")
    code = cmd_resolve(conn, args)
    return code, capsys.readouterr().out


def test_unambiguous_names_resolve(tmp_path, capsys) -> None:
    code, out = run(tmp_path, capsys=capsys)

    assert code == 0
    assert "artemisia            gt_id=31" in out
    assert "great-fountain       gt_id=42" in out


def test_a_name_that_is_a_prefix_of_another_is_flagged_not_guessed(
    tmp_path, capsys
) -> None:
    """'Beehive' is contained in \"Beehive's Indicator\", and 'Lion' in 'Lioness'.
    Both must be reported as ambiguous rather than silently resolved."""
    _, out = run(tmp_path, capsys=capsys)

    assert "ambiguous" in out
    beehive_line = [ln for ln in out.splitlines() if ln.startswith("  Beehive  ")]
    assert beehive_line, "Beehive should be reported, not silently resolved"
    assert "beehive              gt_id=" not in out, "Beehive must not auto-resolve"
    assert "lion                 gt_id=" not in out, "Lion must not auto-resolve"


def test_great_fountain_is_not_confused_with_fountain(tmp_path, capsys) -> None:
    """The registry targets Great Fountain; plain Fountain must not match it."""
    _, out = run(tmp_path, capsys=capsys)

    assert "great-fountain       gt_id=42" in out
    assert "gt_id=41" not in out


def test_missing_geyser_is_reported(tmp_path, capsys) -> None:
    trimmed = {"geysers": [e for e in CATALOGUE["geysers"] if e["name"] != "Artemisia"]}
    _, out = run(tmp_path, trimmed, capsys=capsys)

    assert "Artemisia" in out and "NO MATCH" in out
    assert "artemisia            gt_id=" not in out


def test_bare_list_payload_is_accepted(tmp_path, capsys) -> None:
    """The API may return a bare array rather than a {"geysers": [...]} envelope."""
    _, out = run(tmp_path, CATALOGUE["geysers"], capsys=capsys)

    assert "artemisia            gt_id=31" in out


def test_unreadable_file_fails_cleanly(tmp_path, capsys) -> None:
    conn = db.connect(":memory:")
    db.sync_registry(conn)
    args = argparse.Namespace(file=str(tmp_path / "nope.json"), api_version="v5")

    assert cmd_resolve(conn, args) == 1

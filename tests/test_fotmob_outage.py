"""FotMob refusing us keeps the stored numbers instead of stopping the site.

From 2026-12-01 its API answered 401 to everything but its own pages. The
fetcher raised on its first request and the strict nightly run published
nothing for eleven days, results and fixtures included.
"""
import sqlite3
import sys
import urllib.error
from datetime import datetime, timezone

import pytest

import build_report
import fetch_fotmob
import fetch_preseason

LG = "Premier League"
HELD = "2026-11-30T13:50:00+00:00"
NOW = datetime(2026, 12, 12, 15, tzinfo=timezone.utc)
REFUSED = urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)
DOWN = urllib.error.URLError("timed out")


def _run(tmp_path, monkeypatch, module, error, stored=True):
    """module.main() against a feed that always raises; the requests made."""
    path = tmp_path / "f.sqlite"
    con = sqlite3.connect(path)
    con.executescript(fetch_fotmob.SCHEMA + fetch_preseason.SCHEMA)
    if stored:
        for league in ["Allsvenskan", *fetch_fotmob.BIG_FIVE]:
            # last year's season on purpose: on 1 January Allsvenskan's new
            # one has nothing stored, and that must not stop the site
            con.execute("INSERT INTO fotmob_team_matches (season, league, match_id, "
                        "team, fetched_at) VALUES ('2020',?,'m','A',?)", (league, HELD))
            con.execute("INSERT INTO preseason_matches (league, match_id) "
                        "VALUES (?,'m')", (league,))
    con.commit()
    con.close()
    asked = []

    def get_json(url):
        asked.append(url)
        raise error
    monkeypatch.setattr(module, "DB_PATH", path)
    monkeypatch.setattr(module, "get_json", get_json)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    monkeypatch.setattr(fetch_fotmob, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["x"])
    module.main()
    return asked


@pytest.mark.parametrize("module", [fetch_fotmob, fetch_preseason])
def test_a_refusal_keeps_the_data_and_asks_only_once(tmp_path, monkeypatch, capsys, module):
    asked = _run(tmp_path, monkeypatch, module, REFUSED)
    assert len(asked) == 1
    assert "keeping the" in capsys.readouterr().out


@pytest.mark.parametrize("module", [fetch_fotmob, fetch_preseason])
def test_a_timeout_still_tries_the_other_leagues(tmp_path, monkeypatch, module):
    assert len(_run(tmp_path, monkeypatch, module, DOWN)) == 6


@pytest.mark.parametrize("module", [fetch_fotmob, fetch_preseason])
def test_nothing_stored_is_still_fatal(tmp_path, monkeypatch, module):
    with pytest.raises(urllib.error.HTTPError):
        _run(tmp_path, monkeypatch, module, REFUSED, stored=False)


@pytest.mark.parametrize("module", [fetch_fotmob, fetch_preseason])
def test_a_changed_feed_is_still_fatal(tmp_path, monkeypatch, module):
    with pytest.raises(ValueError):
        _run(tmp_path, monkeypatch, module, ValueError("not JSON"))


def _season(db, held, played_after):
    """`held` matches in both feeds, then more results FotMob never gave us."""
    for i in range(held + played_after):
        day = f"2026-11-{1 + i:02d}" if i < held else f"2026-12-{1 + i - held:02d}"
        db.execute("INSERT INTO matches (event_id, league, season, round, match_date, "
                   "home_team, away_team, home_score, away_score) "
                   "VALUES (?,?,'2026-2027',1,?,'A','B',1,0)", (f"e{i}", LG, day))
        if i < held:
            db.execute("INSERT INTO fotmob_team_matches (season, league, match_id, team, "
                       "match_date, home_away, fetched_at) VALUES ('2026',?,?,'A',?,'h',?)",
                       (LG, f"m{i}", day, HELD))


def test_a_frozen_fotmob_does_not_hand_back_to_older_understat(db):
    _season(db, held=10, played_after=8)
    assert build_report.current_xg_source(db, LG) == "fotmob"


def test_a_half_fetched_season_still_waits(db):
    _season(db, held=10, played_after=0)
    db.execute("DELETE FROM fotmob_team_matches WHERE match_id < 'm5'")
    assert build_report.current_xg_source(db, LG) == "understat"


def test_the_page_says_how_old_the_xg_is(db):
    _season(db, held=10, played_after=0)
    badge = build_report.fotmob_held_badge(db, NOW)
    assert "Premier League and Allsvenskan xG as of 30 November" in badge
    assert "FotMob unreachable" in badge


def test_a_week_without_matches_is_not_an_outage(db):
    """Every fetch rewrites the leaderboards, so they date the last one."""
    _season(db, held=10, played_after=0)
    db.execute("INSERT INTO fotmob_players (season, league, player_id, fetched_at) "
               "VALUES ('2026',?,'p','2026-12-12T14:00:00+00:00')", (LG,))
    assert build_report.fotmob_held_badge(db, NOW) == ""


def test_only_the_live_page_carries_it():
    src = open(build_report.__file__, encoding="utf-8").read()
    assert ("    if not archive:\n        badges += understat_held_badge(db)\n"
            "        badges += fotmob_held_badge(db)") in src

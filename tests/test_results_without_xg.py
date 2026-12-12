"""Results keep the predictions moving when the xG feeds are down."""
from datetime import date, timedelta

import pytest

import build_report

LG = "Allsvenskan"
CLUBS = ["AIK", "Häcken", "Elfsborg", "Sirius"]
START = date(2026, 9, 1)
NOW = date(2026, 11, 20)


def _day(i):
    return (START + timedelta(days=7 * i)).isoformat()


def _xg(db, rounds, goals=1):
    """A round a week in which every side creates 1.0 and scores `goals`."""
    for i in range(rounds):
        for home, away in ((CLUBS[0], CLUBS[1]), (CLUBS[2], CLUBS[3])):
            for team, ha in ((home, "h"), (away, "a")):
                db.execute(
                    "INSERT INTO fotmob_team_matches (season, league, match_id, team, "
                    "match_date, home_away, xg, xga, npxg, npxga, scored, missed) "
                    "VALUES ('2026',?,?,?,?,?,1,1,1,1,?,?)",
                    (LG, f"{i}{home}", team, _day(i), ha, goals, goals))


def _result(db, day, home, away, hs, as_):
    db.execute("INSERT INTO matches (event_id, league, season, match_date, home_team, "
               "away_team, home_score, away_score) VALUES (?,?,'2026',?,?,?,?,?)",
               (f"{day}{home}", LG, day, home, away, hs, as_))


def _strengths(db):
    return build_report._team_strengths(db, LG, as_of=NOW)[0]


def test_a_result_the_feed_is_missing_moves_the_clubs(db):
    _xg(db, 8)
    before = _strengths(db)
    _result(db, _day(9), "AIK", "Häcken", 5, 0)
    after = _strengths(db)
    assert after["AIK"][0] > before["AIK"][0]          # attack up
    assert after["Häcken"][1] > before["Häcken"][1]    # defence leakier
    assert after["AIK"][2] == before["AIK"][2] + 1
    assert after["Elfsborg"] == before["Elfsborg"]


def test_it_counts_half_of_a_match_with_xg(db):
    _xg(db, 8)
    _result(db, _day(9), "AIK", "Häcken", 5, 0)
    half = build_report.PREDICT_HALF_LIFE_DAYS
    old = sum(0.5 ** ((NOW - date.fromisoformat(_day(i))).days / half) for i in range(8))
    new = 0.5 * 0.5 ** ((NOW - date.fromisoformat(_day(9))).days / half)
    assert _strengths(db)["AIK"][0] == pytest.approx((old + 5 * new) / (old + new))


@pytest.mark.parametrize("shift", [-1, 0, 1])
def test_a_match_with_xg_is_not_counted_again(db, shift):
    """Feeds can date a late kick-off a day apart."""
    _xg(db, 8)
    before = _strengths(db)
    day = (date.fromisoformat(_day(7)) + timedelta(days=shift)).isoformat()
    _result(db, day, "AIK", "Häcken", 5, 0)
    assert _strengths(db) == before


def test_goals_are_brought_to_the_level_of_the_blend(db):
    """Two goals a side from 1.0 npxG: another 2-2 is an average match, not
    a better one, so nobody's strength moves."""
    _xg(db, 8, goals=2)
    before = _strengths(db)
    _result(db, _day(9), "AIK", "Häcken", 2, 2)
    assert _strengths(db)["AIK"][0] == pytest.approx(before["AIK"][0])


def test_unplayed_future_and_unknown_matches_are_left_out(db):
    _xg(db, 8)
    before = _strengths(db)
    _result(db, _day(9), "AIK", "Häcken", None, None)
    _result(db, NOW.isoformat(), "AIK", "Häcken", 5, 0)      # on as_of: a leak
    _result(db, _day(10), "Elfsborg", "Nobody FC", 5, 0)
    assert _strengths(db) == before


def test_history_before_the_xg_begins_is_not_dragged_in(db):
    _xg(db, 8)
    before = _strengths(db)
    _result(db, "2026-05-01", "AIK", "Häcken", 5, 0)
    assert _strengths(db) == before

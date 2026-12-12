"""How much is a result without xG worth to the predictions?

Understat went down on 2026-11-03 and FotMob closed its feed on 2026-12-01,
so the newest matches have scores and nothing else. This replays every
stored match as if the xG had stopped GAP days before it: older matches keep
their full npxG+goals blend, newer ones are known by their goals alone, and
those count WEIGHT times as much as a match with xG would. Weight 0 is the
alternative of ignoring them, which is what the site did before.

Goals are scaled to the blend's level first (penalties and own goals put
them a little above non-penalty xG), so adding them cannot shift a club.

The weight is chosen on matches before 2021-07-01 and verified on the rest.
Findings, 2026-12-12 (Brier; held-out matches, full xG / ignored / at 0.5):
  14 days    0.5877   0.5888   0.5883
  42 days    0.5879   0.5908   0.5895
  90 days    0.5871   0.5935   0.5900
  180 days   0.5868   0.5962   0.5908
0.5 is at or within 0.0001 of the best weight at every gap in both eras, so
build_report.PREDICT_RESULT_WEIGHT ships it. Results win back about half of
what losing the xG costs; they do not replace it.

Needs no feed, only football.sqlite. Takes a few minutes.

Usage:
    python outage_lab.py
"""

import math
import sqlite3
from collections import defaultdict

from backtest import (GOALS_BLEND, MIN_PRIOR_MATCHES, _ordinal,
                      index_histories, league_rows, load_team_rows, pair_matches)
from build_report import (DB_PATH, PREDICT_DEEP_POWER, PREDICT_HALF_LIFE_DAYS,
                          PREDICT_LOOKBACK_DAYS, _outcome_probs)

GAPS = [14, 42, 90, 180]
WEIGHTS = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0]
TRAIN_END = _ordinal("2021-07-01")


def sums(rows, day, gap):
    """Weighted sums: rows with xG, rows with goals only, rows with deep."""
    x, g, d = [0.0] * 4, [0.0] * 3, [0.0] * 2
    n = 0
    for r in rows:
        age = day - r["ord"]
        if age <= 0:
            break
        if age > PREDICT_LOOKBACK_DAYS:
            continue
        w = 0.5 ** (age / PREDICT_HALF_LIFE_DAYS)
        n += 1
        if age > gap:
            x[0] += w * ((1 - GOALS_BLEND) * r["npxg"] + GOALS_BLEND * r["scored"])
            x[1] += w * ((1 - GOALS_BLEND) * r["npxga"] + GOALS_BLEND * r["missed"])
            x[2] += w
            x[3] += w * r["scored"]
            if r["deep"] is not None:
                d[0] += w * r["deep"]
                d[1] += w
        else:
            g[0] += w * r["scored"]
            g[1] += w * r["missed"]
            g[2] += w
    return x, g, d, n


def strength(s, weight, scale, side):
    x, g, _, _ = s
    total = x[2] + weight * g[2]
    return (x[side] + weight * scale * g[side]) / total if total else None


def predict(home, away, venue, weight):
    (h, a) = venue
    goals = h[0][3] + a[0][3]
    scale = (h[0][0] + a[0][0]) / goals if goals else 1.0
    mu_h, mu_a = strength(h, weight, scale, 0), strength(a, weight, scale, 0)
    ah, dh = strength(home, weight, scale, 0), strength(home, weight, scale, 1)
    aa, da = strength(away, weight, scale, 0), strength(away, weight, scale, 1)
    if None in (mu_h, mu_a, ah, aa) or not mu_a or not mu_h:
        return None
    mu, root = (mu_h + mu_a) / 2, math.sqrt(mu_h / mu_a)
    lh, la = ah * da / mu * root, aa * dh / mu / root
    deep_sum, deep_w = h[2][0] + a[2][0], h[2][1] + a[2][1]
    if deep_sum and home[2][0] and away[2][0]:
        league = deep_sum / deep_w
        lh *= (home[2][0] / home[2][1] / league) ** PREDICT_DEEP_POWER
        la *= (away[2][0] / away[2][1] / league) ** PREDICT_DEEP_POWER
    return _outcome_probs(max(.1, min(6., lh)), max(.1, min(6., la)))


def main():
    db = sqlite3.connect(DB_PATH)
    rows = load_team_rows(db)
    # this season sits in the database from both feeds; keep to seasons that
    # came from one
    rows = [r for r in rows if r["season"] < "2026"]
    matches, hist = pair_matches(rows), index_histories(rows)
    venue_rows = {(lg, ha): [r for r in rs if r["ha"] == ha]
                  for lg, rs in league_rows(rows).items() for ha in "ha"}
    for era in ("chosen on (before 2021-07)", "held out (2021-07 on)"):
        train = era.startswith("chosen")
        picked = [m for m in matches if (m["ord"] < TRAIN_END) == train]
        print(f"\n{era}: Brier, and t against ignoring the results (weight 0)")
        print("  gap   n      full xG " + "".join(f"     w={w:<4}" for w in WEIGHTS))
        for gap in GAPS:
            cache, diffs, total, full, n = {}, defaultdict(list), defaultdict(float), 0.0, 0
            for m in picked:
                day, lg = m["ord"], m["league"]
                if (lg, day) not in cache:
                    cache[lg, day] = tuple(
                        tuple(sums(venue_rows[lg, ha], day, g) for ha in "ha")
                        for g in (gap, 0))
                teams = [[sums(hist[lg, m[s]], day, g) for s in ("home", "away")]
                         for g in (gap, 0)]
                if min(t[3] for t in teams[0]) < MIN_PRIOR_MATCHES:
                    continue
                o = (0 if m["home_goals"] > m["away_goals"]
                     else 1 if m["home_goals"] == m["away_goals"] else 2)
                brier = lambda p: sum((q - (i == o)) ** 2 for i, q in enumerate(p))
                ps = [predict(*teams[0], cache[lg, day][0], w) for w in WEIGHTS]
                if None in ps:
                    continue
                n += 1
                full += brier(predict(*teams[1], cache[lg, day][1], 0))
                bs = [brier(p) for p in ps]
                for w, b in zip(WEIGHTS, bs):
                    total[w] += b
                    diffs[w].append(b - bs[0])
            line = f"  {gap:3d} {n:6d}  {full / n:.4f} "
            for w in WEIGHTS:
                d = diffs[w]
                mean = sum(d) / n
                sd = math.sqrt(sum((v - mean) ** 2 for v in d) / n)
                t = mean / (sd / math.sqrt(n)) if sd else 0
                line += f" {total[w] / n:.4f}({t:+.0f})"
            print(line, flush=True)


if __name__ == "__main__":
    main()

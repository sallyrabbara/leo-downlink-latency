"""A criterion for whether inter-plane phasing is worth anything to you.

constellation.py, robustness.py and networks.py between them establish an
empirical result and a boundary on it: zero phasing costs about 5x in
delivered latency over a polar ground network, nothing at all over a
mid-latitude one. That is a finding, not an explanation, and it is useless to
anyone whose system is not the one simulated here.

This derives the governing quantities, and they turn out to be two, both
computable from orbital geometry alone -- no link budget, no queue, no
scheduling, and without trying a single value of F.

  w(F)  WASTED OVERLAP. The fraction of satellite-visibility time at a station
        during which the antenna is already busy with another satellite. This
        is the resource phasing recovers. If w(0) is zero there is nothing to
        recover and phasing cannot help, whatever else is true.

  rho   SATURATION. Total satellite-visibility time demanded at the busiest
        station, over the antenna-time available. This is what recovered
        contact time is worth. Near rho = 1 a recovered minute is precious;
        at rho = 0.2 the station has idle capacity anyway and recovering
        overlap buys little.

The claim is that the product

        Pi = [w(0) - min_F w(F)] * rho

orders the benefit, and that Pi = 0 is a sufficient condition for phasing to
be irrelevant. Pi is a screening number: it costs one pass-geometry run and
tells a mission designer whether this parameter is worth their attention.

A WORKED CONSEQUENCE, AND A PARITY NOBODY SHOULD GUESS

w(F) is not monotone in F and its structure differs by station latitude. Over
the mid-latitude network the even phasing factors waste nothing and the odd
ones waste about 16%; over the equatorial network that is exactly inverted.
So the phasing factor that is optimal at one latitude band can be the worst at
another, which is not something a coverage-driven choice of F would ever
surface.

Run with:

    python theory.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import random
import statistics
import sys

import numpy as np

import networks as N
import robustness as R
from orbits import find_passes
from run_study import DURATION_S, EPOCH_JD

ORIENTATIONS = 12
ALTITUDE = 550.0
SEED = 20261230
STEP_S = 20.0


def pass_list(sats, stations):
    return find_passes(sats, stations, EPOCH_JD, DURATION_S, step_s=STEP_S)


def wasted_overlap(passes, stations, antennas=1):
    """Fraction of visibility time lost because the antenna is already busy."""
    total = excess = 0.0
    for s in stations:
        iv = [(p.start_s, p.end_s) for p in passes if p.station == s.name]
        if not iv:
            continue
        ev = sorted([(a, 1) for a, _ in iv] + [(b, -1) for _, b in iv])
        v, prev = 0, ev[0][0]
        for t, d in ev:
            if t > prev:
                total += v * (t - prev)
                excess += max(v - antennas, 0) * (t - prev)
            prev = t
            v += d
    return excess / total if total else 0.0


def saturation(passes, stations, antennas=1):
    """Visibility demanded at the busiest station, over antenna-time there."""
    best = 0.0
    for s in stations:
        vis = sum(p.end_s - p.start_s for p in passes if p.station == s.name)
        best = max(best, vis / (antennas * DURATION_S))
    return best


def screening_number(stations, raan0=0.0, ma0=0.0, altitude=ALTITUDE,
                     phasings=range(6)):
    """Pi, and the pieces of it. Geometry only; no F is simulated."""
    ws = {}
    rho = 0.0
    for f in phasings:
        ps = pass_list(R.walker(raan0, ma0, f, altitude), stations)
        ws[f] = wasted_overlap(ps, stations)
        if f == 0:
            rho = saturation(ps, stations)
    recoverable = ws[0] - min(ws.values())
    return recoverable * rho, recoverable, rho, ws


def check(failures, ok, description):
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    failures: list[str] = []
    print("=" * 74)
    print("A screening criterion: is inter-plane phasing worth anything here?")
    print("=" * 74)

    print("\n[1] The two quantities, at the nominal orientation")
    print(f"    {'network':12s}{'w(F=0)':>9}{'min w':>8}{'recover':>9}"
          f"{'rho':>7}{'Pi':>8}")
    nominal = {}
    for name, net in N.NETWORKS.items():
        pi, rec, rho, ws = screening_number(net)
        nominal[name] = (pi, rec, rho, ws)
        print(f"    {name:12s}{100*ws[0]:8.1f}%{100*min(ws.values()):7.1f}%"
              f"{100*rec:8.1f}%{rho:7.2f}{pi:8.3f}")

    print("\n[2] The parity nobody would guess")
    for name, net in N.NETWORKS.items():
        ws = nominal[name][3]
        even = statistics.mean(ws[f] for f in (0, 2, 4))
        odd = statistics.mean(ws[f] for f in (1, 3, 5))
        print(f"    {name:12s} even F waste {100*even:5.1f}%, "
              f"odd F waste {100*odd:5.1f}%  "
              f"-> prefer {'odd' if odd < even else 'even'} F")
    print("    The best phasing factor at one latitude band can be the worst")
    print("    at another. A coverage-driven choice of F would never show this.")

    print(f"\n[3] Does Pi order the measured benefit? "
          f"{ORIENTATIONS} orientations per network")
    rows = []
    for name, net in N.NETWORKS.items():
        rng = random.Random(SEED)
        pis, gains = [], []
        for _ in range(ORIENTATIONS):
            raan0 = rng.uniform(0.0, 360.0)
            ma0 = rng.uniform(0.0, 360.0)
            pi, rec, rho, _ws = screening_number(net, raan0, ma0)
            meds = {f: R.median_latency(R.walker(raan0, ma0, f, ALTITUDE),
                                        net, ALTITUDE)[0]
                    for f in range(6)}
            gain = meds[0] / min(meds.values())
            pis.append(pi)
            gains.append(gain)
            rows.append((name, pi, gain))
        print(f"    {name:12s} Pi {statistics.mean(pis):6.3f} +- "
              f"{statistics.pstdev(pis):5.3f}   "
              f"gain {statistics.mean(gains):5.2f}x +- "
              f"{statistics.pstdev(gains):4.2f}")

    pi_all = np.array([r[1] for r in rows])
    gn_all = np.array([r[2] for r in rows])
    r_s = np.corrcoef(np.argsort(np.argsort(pi_all)),
                      np.argsort(np.argsort(gn_all)))[0, 1]
    print(f"\n    Spearman rank correlation between Pi and measured gain: "
          f"{r_s:.3f}  (n={len(rows)})")

    print("\n[4] Checks")

    ok = nominal["midlat"][1] < 1e-9
    check(failures, ok,
          "the mid-latitude null is explained: nothing to recover at F=0")

    ok = nominal["midlat"][0] < min(nominal["polar"][0],
                                    nominal["equatorial"][0])
    check(failures, ok, "Pi is smallest where the measured gain was smallest")

    ok = nominal["polar"][0] > nominal["equatorial"][0]
    check(failures, ok,
          f"Pi ranks polar ({nominal['polar'][0]:.3f}) above equatorial "
          f"({nominal['equatorial'][0]:.3f}), as the measurements do, although "
          f"equatorial has more overlap to recover")

    ok = nominal["equatorial"][3][1] < nominal["equatorial"][3][0]
    check(failures, ok,
          "at the equator an odd F wastes less than F=0, predicting the F=1 "
          "winner networks.py measured")

    ok = r_s > 0.7
    check(failures, ok,
          f"Pi ranks the measured benefit across all {len(rows)} runs "
          f"(Spearman {r_s:.2f})")

    print("\n" + "=" * 74)
    if failures:
        print(f"FAILED: {len(failures)} check(s)")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

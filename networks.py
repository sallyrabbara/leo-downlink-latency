"""Does the phasing result depend on having a polar ground network?

robustness.py showed the phasing gain survives randomising the constellation's
orientation. It did not touch the ground network, which is the other thing that
could be carrying the result. Three of the six default stations sit above 68
degrees north, and a sun-synchronous satellite crosses those latitudes on
nearly every orbit. That is precisely where contention is worst, so it is fair
to ask whether phasing matters anywhere else.

Three alternative networks, all six real sites, matched in count and in
assumed data rate so only the latitude band differs:

  polar        the repository's default
  midlat       teleports between 25 and 41 degrees
  equatorial   launch and tracking sites within 11 degrees of the equator

If the gain holds in all three, phasing is a property of the constellation. If
it collapses at the equator, the earlier result is really a statement about
polar ground segments, which is worth knowing and worth saying.

Run with:

    python networks.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import json
import random
import statistics
import sys

from orbits import GroundStation
from robustness import ALTITUDES, N_PLANES, N_SATS, PHASINGS, median_latency, walker
from run_study import DEFAULT_NETWORK

SCENARIOS = 20
SEED = 20261230

# Real sites. Rates are held at the default 300 Mb/s so that latitude is the
# only thing that varies between networks.
MIDLAT = [
    GroundStation("Madrid",          40.43,   -4.25, 0.72, 5.0, 300.0),
    GroundStation("Miyun",           40.45,  116.78, 0.08, 5.0, 300.0),
    GroundStation("Wallops",         37.94,  -75.46, 0.01, 5.0, 300.0),
    GroundStation("Santiago",       -33.15,  -70.67, 0.73, 5.0, 300.0),
    GroundStation("Perth",          -31.80,  115.89, 0.02, 5.0, 300.0),
    GroundStation("Hartebeesthoek", -25.89,   27.69, 1.555, 5.0, 300.0),
]

EQUATORIAL = [
    GroundStation("Kourou",           5.25,  -52.80, 0.01, 5.0, 300.0),
    GroundStation("Malindi",         -2.996,  40.19, 0.01, 5.0, 300.0),
    GroundStation("Singapore",        1.35,  103.82, 0.01, 5.0, 300.0),
    GroundStation("Cotopaxi",        -0.62,  -78.58, 3.57, 5.0, 300.0),
    GroundStation("Christmas Island", -10.49, 105.63, 0.26, 5.0, 300.0),
    GroundStation("Libreville",       0.39,    9.45, 0.01, 5.0, 300.0),
]

NETWORKS = {
    "polar": DEFAULT_NETWORK,
    "midlat": MIDLAT,
    "equatorial": EQUATORIAL,
}


def check(failures, ok, description):
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    failures = []
    altitude = 550.0
    print("=" * 74)
    print("Does the phasing gain need a polar ground network?")
    print("=" * 74)

    print("\n[1] The three networks")
    for name, net in NETWORKS.items():
        lats = [s.lat_deg for s in net]
        print(f"    {name:11s} {len(net)} sites, "
              f"latitudes {min(lats):+6.1f} to {max(lats):+6.1f}, "
              f"mean |lat| {statistics.mean(abs(l) for l in lats):4.1f} deg")

    print(f"\n[2] {SCENARIOS} randomised orientations per network, "
          f"all phasings, {altitude:.0f} km")
    results = {}
    for name, net in NETWORKS.items():
        rng = random.Random(SEED)
        gains, baselines, bests, best_fs = [], [], [], {}
        for i in range(SCENARIOS):
            raan0 = rng.uniform(0.0, 360.0)
            ma0 = rng.uniform(0.0, 360.0)
            meds = {}
            for f in PHASINGS:
                med, _ = median_latency(walker(raan0, ma0, f, altitude), net,
                                        altitude)
                meds[f] = med
            bf = min(meds, key=lambda f: meds[f])
            best_fs[bf] = best_fs.get(bf, 0) + 1
            if meds[bf] > 0:
                gains.append(meds[0] / meds[bf])
            baselines.append(meds[0])
            bests.append(meds[bf])
        results[name] = (gains, baselines, bests, best_fs)
        g = sorted(gains)
        print(f"    {name:11s} median gain {statistics.median(g):5.2f}x  "
              f"range {min(g):4.2f}-{max(g):5.2f}x  "
              f"helps >5% in {sum(1 for x in g if x > 1.05):2d}/{len(g)}")

    print("\n[3] What the latency actually is, median over scenarios")
    print(f"    {'network':12s}{'F=0':>12}{'best F':>12}{'winner':>10}")
    for name in NETWORKS:
        _g, base, best, best_fs = results[name]
        top = max(best_fs, key=lambda f: best_fs[f])
        print(f"    {name:12s}{statistics.median(base)/60:10.1f} m"
              f"{statistics.median(best)/60:10.1f} m{'F=' + str(top):>10}")

    print("\n[4] Checks")
    for name in NETWORKS:
        g = results[name][0]
        ok = all(x >= 0.999 for x in g)
        check(failures, ok, f"{name}: correcting phasing never hurt "
                            f"({min(g):.2f}x worst case)")
    for name in NETWORKS:
        g = results[name][0]
        ok = statistics.median(g) > 1.05
        check(failures, ok, f"{name}: median gain "
                            f"{statistics.median(g):.2f}x")

    with open("/tmp/netgains.json", "w") as fh:
        json.dump({k: v[0] for k, v in results.items()}, fh)

    eq = statistics.median(results["equatorial"][0])
    po = statistics.median(results["polar"][0])
    print(f"\n    Equatorial gain is {eq/po:.2f} of the polar gain.")
    if eq > 1.5:
        print("    The effect is not a property of polar ground segments.")
    else:
        print("    The effect weakens badly away from the poles. The earlier")
        print("    result is really about polar ground networks, and the paper")
        print("    must say so.")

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

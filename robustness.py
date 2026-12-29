"""Try to break the phasing result.

The headline from constellation.py came from one configuration: plane 0 at
RAAN 0, satellites at mean anomaly 0, one epoch, one six-station network. The
phasing gain could easily be an artefact of where the stations happened to sit
relative to the planes at that moment.

This randomises what was arbitrary and reports a distribution rather than a
number.

WHAT IS RANDOMISED

  raan_offset   rotates the whole constellation in inertial longitude
  ma_offset     slides every satellite along its orbit together
  stations      a random subset of the six-station network

Rotating the constellation in RAAN is equivalent to changing the epoch's GMST,
because the stations are Earth-fixed and the thing that matters is the angle
between the planes and the ground network. So this covers the "it was that
day's geometry" objection without touching run_case's epoch.

What it does not cover: seasonal drift over months, and alternative networks
that are not subsets of this one.

THE QUESTION IT ASKS

Not "is F=2 good" but "is F=0 a trap". Those are different claims and the
second is much stronger. Every phasing factor is evaluated in every scenario.
"""

from __future__ import annotations

import math
import random
import statistics
import sys

import run_study
from downlink import LinkModel, build_tasking, schedule_contacts, simulate
from orbits import build_satellite, find_passes
from run_study import (DEFAULT_NETWORK, DURATION_S, EPOCH_JD, SCENE_GB,
                       SCENES_PER_ORBIT, STORAGE_GB)

N_SATS = 12
N_PLANES = 6
ALTITUDES = (550.0, 700.0)
PHASINGS = tuple(range(N_PLANES))
SCENARIOS = 60
STEP_S = 60.0
SEED = 20261229


def walker(raan_offset, ma_offset, phasing, altitude_km):
    sats = []
    k = 1
    per_plane = N_SATS // N_PLANES
    for plane in range(N_PLANES):
        raan = (raan_offset + 360.0 * plane / N_PLANES) % 360.0
        for slot in range(per_plane):
            ma = (ma_offset + 360.0 * slot / per_plane
                  + 360.0 * phasing * plane / N_SATS) % 360.0
            sats.append(build_satellite(altitude_km, raan, ma, EPOCH_JD,
                                        satnum=k))
            k += 1
    return sats


def median_latency(sats, stations, altitude_km):
    """Same pipeline as everywhere else, with stranded scenes counted in."""
    link = LinkModel(reference_range_km=altitude_km)
    passes = find_passes(sats, stations, EPOCH_JD, DURATION_S, step_s=STEP_S)
    contacts, rejected = schedule_contacts(passes)
    acqs = build_tasking(len(sats), DURATION_S, SCENES_PER_ORBIT, SCENE_GB)
    res = simulate(acqs, contacts, {s.name: s for s in stations}, link,
                   STORAGE_GB, rejected)
    scenes = sorted(res.latencies_s + res.stranded_wait_s)
    if not scenes:
        return float("nan"), 1.0
    med = scenes[(len(scenes) - 1) // 2]
    return med, res.stranded / res.acquired if res.acquired else 1.0


def main() -> int:
    rng = random.Random(SEED)
    print("=" * 74)
    print("Robustness: is the phasing gain real, or was it that day's geometry?")
    print("=" * 74)
    print(f"\n{SCENARIOS} scenarios. Each randomises the constellation's RAAN")
    print("offset, its mean-anomaly offset, and which stations exist.")
    print(f"Every phasing factor 0..{N_PLANES-1} is evaluated in every scenario,")
    print("at both altitudes. Ratios are taken within a scenario, so the")
    print("station count cannot confound them.\n")

    gains = {alt: [] for alt in ALTITUDES}
    f0_is_worst = {alt: 0 for alt in ALTITUDES}
    best_f_counts = {}
    rows = []

    for i in range(SCENARIOS):
        raan0 = rng.uniform(0.0, 360.0)
        ma0 = rng.uniform(0.0, 360.0)
        k = rng.choice([4, 5, 6])
        stations = rng.sample(DEFAULT_NETWORK, k)
        for alt in ALTITUDES:
            meds = {}
            for f in PHASINGS:
                med, _strand = median_latency(
                    walker(raan0, ma0, f, alt), stations, alt)
                meds[f] = med
            best_f = min(meds, key=lambda f: meds[f])
            gain = meds[0] / meds[best_f] if meds[best_f] > 0 else float("nan")
            gains[alt].append(gain)
            if meds[0] == max(meds.values()):
                f0_is_worst[alt] += 1
            best_f_counts[best_f] = best_f_counts.get(best_f, 0) + 1
            rows.append((i, alt, k, meds, best_f, gain))
        if (i + 1) % 10 == 0:
            print(f"    {i+1}/{SCENARIOS} scenarios done", flush=True)

    print("\n[1] Distribution of the gain from choosing phasing well")
    print(f"    {'altitude':>10}{'median':>9}{'IQR':>18}{'min':>8}{'max':>8}"
          f"{'F=0 worst':>12}")
    for alt in ALTITUDES:
        g = sorted(gains[alt])
        q1 = g[len(g) // 4]
        q3 = g[(3 * len(g)) // 4]
        print(f"    {alt:8.0f}km{statistics.median(g):8.2f}x"
              f"{q1:9.2f}-{q3:<8.2f}{min(g):7.2f}x{max(g):7.2f}x"
              f"{100*f0_is_worst[alt]/SCENARIOS:10.0f}%")

    print("\n[2] How often does phasing help at all?")
    for alt in ALTITUDES:
        g = gains[alt]
        helps = sum(1 for x in g if x > 1.05)
        big = sum(1 for x in g if x > 2.0)
        print(f"    {alt:.0f} km: better by >5% in {helps}/{len(g)} scenarios, "
              f">2x in {big}/{len(g)}")

    print("\n[3] Which phasing factor wins")
    for f in sorted(best_f_counts):
        print(f"    F={f}: best in {best_f_counts[f]:3d} of "
              f"{SCENARIOS*len(ALTITUDES)} scenario-altitudes")

    print("\n[4] Verdict")
    all_g = gains[550.0] + gains[700.0]
    med_all = statistics.median(all_g)
    worst = min(all_g)
    never_hurts = all(x >= 0.999 for x in all_g)
    print(f"    Median gain {med_all:.2f}x, worst case {worst:.2f}x.")
    print(f"    Choosing phasing never made things worse: {never_hurts}")
    if med_all > 1.5 and worst > 1.0:
        print("    The effect survives. It is not that day's geometry.")
    elif med_all > 1.2:
        print("    The effect survives but is weaker and more variable than")
        print("    the single-configuration headline suggested.")
    else:
        print("    The effect does NOT survive. The headline was an artefact")
        print("    of the one configuration it was measured in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

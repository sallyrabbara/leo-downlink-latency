"""Why does F=2 beat F=5, when F=5 spreads the satellites more evenly?

This was the open question left by theory.py and recorded as limitation 9 in
the README. Pi ranks the phasing factors correctly, but the obvious mechanical
story does not, and "Pi gets it right" is not an explanation.

THE STORY THAT FAILS

With T = 12 satellites in P = 6 planes the inter-plane offset is 30F degrees of
mean anomaly, so satellite (plane p, slot s) sits at

    MA = 30*F*p + 180*s  (mod 360)

giving 2 distinct mean anomalies at F=0, 12 at F=1 and F=5, 6 at F=2 and F=4,
and 4 at F=3. At a polar station the pass time is set by when a spacecraft
reaches the high-latitude part of its orbit, which is its mean anomaly, so the
spread of mean anomalies ought to be the spread of arrival times.

Measured at Svalbard, it is: F=5 spreads arrivals most evenly of any phasing
(inter-arrival coefficient of variation 0.26) and F=0 least (1.72). But F=5
does not win. F=2, with half as many distinct mean anomalies and a CoV of 0.45,
delivers data faster.

A HYPOTHESIS, AND ITS REFUTATION

The first explanation tried here was that a collision is not in itself
expensive, and what costs latency is how long a spacecraft waits after losing
one. Under F=2 the spacecraft arrive in pairs, so a rejected pass should have a
partner minutes away; under F=5 they are spread out, so a rejected pass should
wait most of an orbit. The prediction was that F=2 would collide MORE often and
still win, with deferral doing the ordering.

Both halves were wrong, and the script keeps the measurement that killed them:

  - F=2 rejects FEWER passes than F=5 (26.4% against 33.3%), not more.
  - Median deferral does not order the outcome (Spearman +0.31), even though
    F=2's deferral really is 4x shorter.

So the pairing story was the wrong mechanism even where its sub-claims held.

WHAT IS ACTUALLY GOING ON

Rejections are not one thing. schedule_contacts turns a pass away for three
different reasons, and two of them mean opposite things:

  - the ground antenna is already serving another spacecraft. This is a real
    loss: the data stays aboard.
  - the spacecraft's own antenna is already busy on another pass. This is not
    a loss at all. The spacecraft is busy DELIVERING data; the rejection is a
    symptom of abundance, not scarcity.
  - the pass is shorter than setup plus teardown, which is nearly constant
    across phasings.

Separated, they point in opposite directions: ground-antenna contention orders
the latency (Spearman +0.94) and spacecraft-antenna contention orders it
INVERSELY (-0.89). The total rejection rate ranks the six phasings perfectly in
this sample, but that is partly luck, since it adds two components of opposite
sign; the ground-antenna share is the one that means something.

F=2 wins because it provokes 2.7% ground-antenna rejections against F=5's 6.9%.
And the reason is closed-form, not statistical: under F=2 the satellites that
share a mean anomaly sit in planes exactly 180 degrees apart in RAAN -- the
same point in the orbit, on opposite sides of the Earth. They are never above
the same ground station at the same time. The clustering that arrival-evenness
penalises is clustering in PHASE, not in VISIBILITY. F=5 spreads all twelve
into distinct phases, which is optimal as seen from one station and does
nothing to stop spacecraft in different planes converging on the same
high-latitude antenna.

Run with:

    python phasing_mechanism.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import random
import statistics
import sys

import numpy as np

from downlink import (LinkModel, build_tasking, schedule_contacts, simulate)
from orbits import build_satellite, find_passes
from run_study import (DEFAULT_NETWORK, DURATION_S, EPOCH_JD, SCENE_GB,
                       SCENES_PER_ORBIT, STORAGE_GB)

N_SATS = 12
N_PLANES = 6
ALTITUDE_KM = 550.0
STEP_S = 60.0
PHASINGS = range(6)
ORIENTATIONS = 6
SEED = 20270101
BUSIEST = "Svalbard"

# schedule_contacts' own bracketing, repeated so the replica below matches it.
SETUP_S = 60.0
TEARDOWN_S = 30.0


def walker(phasing, raan_offset=0.0, ma_offset=0.0):
    sats = []
    k = 1
    per_plane = N_SATS // N_PLANES
    for plane in range(N_PLANES):
        raan = (raan_offset + 360.0 * plane / N_PLANES) % 360.0
        for slot in range(per_plane):
            ma = (ma_offset + 360.0 * slot / per_plane
                  + 360.0 * phasing * plane / N_SATS) % 360.0
            sats.append(build_satellite(ALTITUDE_KM, raan, ma, EPOCH_JD,
                                        satnum=k))
            k += 1
    return sats


def distinct_mean_anomalies(phasing):
    """How many distinct orbital phases the phasing produces. Closed form."""
    per_plane = N_SATS // N_PLANES
    return len({round((360.0 * slot / per_plane
                       + 360.0 * phasing * plane / N_SATS) % 360.0, 6)
                for plane in range(N_PLANES) for slot in range(per_plane)})


def phase_sharing(phasing):
    """Which planes share a mean anomaly, and how far apart they are in RAAN.

    Closed form, no propagation: this is the geometry of the Walker pattern
    itself. Returns (pairs_sharing_a_phase, separations_in_deg).
    """
    per_plane = N_SATS // N_PLANES
    slots: dict[float, list[int]] = {}
    for plane in range(N_PLANES):
        for slot in range(per_plane):
            ma = round((360.0 * slot / per_plane
                        + 360.0 * phasing * plane / N_SATS) % 360.0, 6)
            slots.setdefault(ma, []).append(plane)
    seps = []
    shared = 0
    for planes in slots.values():
        if len(planes) < 2:
            continue
        shared += 1
        for i in range(len(planes)):
            for j in range(i + 1, len(planes)):
                d = abs(360.0 * planes[i] / N_PLANES
                        - 360.0 * planes[j] / N_PLANES)
                seps.append(min(d, 360.0 - d))
    return shared, seps


def arrival_cov(passes, station_name):
    """Coefficient of variation of gaps between pass starts at one station.

    The metric that ought to have worked. Low means evenly spaced arrivals.
    """
    starts = sorted(p.start_s for p in passes if p.station == station_name)
    if len(starts) < 3:
        return float("nan")
    gaps = np.diff(starts)
    mean = gaps.mean()
    return float(gaps.std() / mean) if mean > 0 else float("nan")


def classify_rejections(passes, antennas=None):
    """Replay schedule_contacts, recording WHY each pass is turned away.

    This duplicates the scheduler rather than calling it, because the reason
    for a rejection is not in its return value. The duplication is the risk,
    so evaluate() checks the replica against the real scheduler on every run
    and the whole study fails if they ever disagree.
    """
    antennas = antennas or {}
    sat_busy_until: dict[int, float] = {}
    station_slots: dict[str, list[float]] = {}
    accepted = 0
    reasons = {"too_short": 0, "sat_busy": 0, "station_busy": 0}

    for p in sorted(passes, key=lambda x: x.start_s):
        usable_start = p.start_s + SETUP_S
        usable_end = p.end_s - TEARDOWN_S
        if usable_end <= usable_start:
            reasons["too_short"] += 1
            continue
        if usable_start < sat_busy_until.get(p.satellite, -1e18):
            reasons["sat_busy"] += 1
            continue
        slots = station_slots.setdefault(
            p.station, [-1e18] * max(1, antennas.get(p.station, 1)))
        free = [i for i, busy in enumerate(slots) if usable_start >= busy]
        if not free:
            reasons["station_busy"] += 1
            continue
        slot = min(free, key=lambda i: slots[i])
        accepted += 1
        sat_busy_until[p.satellite] = p.end_s
        slots[slot] = p.end_s
    return accepted, reasons


def deferral_times(contacts, rejected):
    """How long a spacecraft waits after losing a pass to contention.

    Kept from the refuted hypothesis, because the refutation is a result: the
    deferral really is shorter under F=2 and it still does not order the
    outcome. A rejected pass with no later contact is counted separately
    rather than averaged in as a number.
    """
    by_sat: dict[int, list[float]] = {}
    for c in contacts:
        by_sat.setdefault(c.pass_.satellite, []).append(c.start_s)
    for k in by_sat:
        by_sat[k].sort()

    waits, orphaned = [], 0
    for p in rejected:
        nxt = [t for t in by_sat.get(p.satellite, []) if t >= p.start_s]
        if nxt:
            waits.append(nxt[0] - p.start_s)
        else:
            orphaned += 1
    return waits, orphaned


def evaluate(phasing, raan_offset, ma_offset):
    """One phasing at one orientation: predictors and the measured outcome."""
    sats = walker(phasing, raan_offset, ma_offset)
    passes = find_passes(sats, DEFAULT_NETWORK, EPOCH_JD, DURATION_S,
                         step_s=STEP_S)
    contacts, rejected = schedule_contacts(passes)

    accepted, reasons = classify_rejections(passes)
    faithful = (accepted == len(contacts)
                and sum(reasons.values()) == len(rejected))

    link = LinkModel(reference_range_km=ALTITUDE_KM)
    acqs = build_tasking(len(sats), DURATION_S, SCENES_PER_ORBIT, SCENE_GB)
    res = simulate(acqs, contacts, {s.name: s for s in DEFAULT_NETWORK}, link,
                   STORAGE_GB, rejected)
    scenes = sorted(res.latencies_s + res.stranded_wait_s)
    median_s = scenes[(len(scenes) - 1) // 2] if scenes else float("nan")

    waits, orphaned = deferral_times(contacts, rejected)
    n = len(passes) or 1
    return {
        "cov": arrival_cov(passes, BUSIEST),
        "rejected_frac": len(rejected) / n,
        "station_busy": reasons["station_busy"] / n,
        "sat_busy": reasons["sat_busy"] / n,
        "too_short": reasons["too_short"] / n,
        "deferral_s": statistics.median(waits) if waits else float("nan"),
        "orphaned": orphaned,
        "median_s": median_s,
        "faithful": faithful,
    }


def spearman(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 3:
        return float("nan")
    rank = lambda x: np.argsort(np.argsort(x))
    return float(np.corrcoef(rank(a[ok]), rank(b[ok]))[0, 1])


def check(failures, ok, description):
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    failures: list[str] = []
    print("=" * 78)
    print("Why does F=2 beat F=5? Phase clustering is not visibility clustering")
    print("=" * 78)

    rng = random.Random(SEED)
    orientations = [(rng.uniform(0, 360), rng.uniform(0, 360))
                    for _ in range(ORIENTATIONS)]

    print(f"\n[1] 6 phasings x {ORIENTATIONS} orientations, {N_SATS} "
          f"satellites in {N_PLANES} planes at {ALTITUDE_KM:.0f} km")
    print(f"    {'F':>2} {'MAs':>4} {'CoV':>6} {'stn busy':>9} {'sat busy':>9}"
          f" {'short':>6} {'defer':>7} {'median lat':>11}")

    table, all_faithful = {}, True
    for f in PHASINGS:
        runs = [evaluate(f, r, m) for r, m in orientations]
        all_faithful &= all(r["faithful"] for r in runs)
        agg = {k: statistics.mean([r[k] for r in runs if np.isfinite(r[k])])
               for k in ("cov", "rejected_frac", "station_busy", "sat_busy",
                         "too_short", "deferral_s", "median_s")}
        table[f] = agg
        print(f"    {f:>2} {distinct_mean_anomalies(f):>4}"
              f" {agg['cov']:>6.2f} {100*agg['station_busy']:>8.1f}%"
              f" {100*agg['sat_busy']:>8.1f}% {100*agg['too_short']:>5.1f}%"
              f" {agg['deferral_s']/60:>6.1f}m {agg['median_s']/60:>10.1f}m",
              flush=True)

    fs = list(PHASINGS)
    lat = [table[f]["median_s"] for f in fs]

    print("\n[2] Which predictor orders the six phasings?")
    print(f"    {'predictor':<38}{'Spearman vs median latency':>26}")
    for name, key in (
            ("arrival evenness at the busiest site", "cov"),
            ("median deferral after a rejection", "deferral_s"),
            ("total rejection rate", "rejected_frac"),
            ("spacecraft's own antenna busy", "sat_busy"),
            ("ground antenna busy", "station_busy")):
        series = [table[f][key] for f in fs]
        print(f"    {name:<38}{spearman(series, lat):>+26.3f}")
    print("\n    The two antenna constraints have OPPOSITE signs. A pass lost")
    print("    because the ground station is busy is data left aboard; a pass")
    print("    lost because the spacecraft is busy means it is already")
    print("    delivering. Summing them into one rejection rate hides that.")

    print("\n[3] Why F=2 spreads its load better, in closed form")
    for f in (2, 5):
        shared, seps = phase_sharing(f)
        if shared:
            uniq = sorted(set(round(s, 3) for s in seps))
            print(f"    F={f}: {shared} mean anomalies shared by two planes, "
                  f"RAAN separation {uniq} deg")
        else:
            print(f"    F={f}: every satellite has a mean anomaly to itself")
    print("    Under F=2 every co-phased pair is half a world apart in RAAN:")
    print("    same point in the orbit, antipodal ground track, so the two are")
    print("    never above one station together. F=5 spreads the phases and")
    print("    leaves the ground-station conflicts to chance.")

    print("\n[4] Checks")
    check(failures, all_faithful,
          "the rejection-reason replica agrees with schedule_contacts on "
          "every run (accepted and rejected counts both match)")

    evenest = min(fs, key=lambda f: table[f]["cov"])
    best = min(fs, key=lambda f: table[f]["median_s"])
    check(failures, evenest != best,
          f"the evenest phasing (F={evenest}) is not the best (F={best}), so "
          f"evenness is not the mechanism")
    check(failures, abs(spearman([table[f]["cov"] for f in fs], lat)) < 0.6,
          f"arrival evenness does not order the outcome "
          f"(Spearman {spearman([table[f]['cov'] for f in fs], lat):+.2f})")

    # The refuted hypothesis, kept as a standing result.
    check(failures, table[2]["rejected_frac"] < table[5]["rejected_frac"],
          f"F=2 rejects FEWER passes than F=5 "
          f"({100*table[2]['rejected_frac']:.1f}% vs "
          f"{100*table[5]['rejected_frac']:.1f}%), refuting the pairing "
          f"hypothesis that it should collide more and win anyway")
    defer_rho = spearman([table[f]["deferral_s"] for f in fs], lat)
    check(failures, abs(defer_rho) < 0.6,
          f"deferral does not order the outcome either (Spearman "
          f"{defer_rho:+.2f}), though F=2's deferral is "
          f"{table[5]['deferral_s']/table[2]['deferral_s']:.1f}x shorter")

    stn_rho = spearman([table[f]["station_busy"] for f in fs], lat)
    sat_rho = spearman([table[f]["sat_busy"] for f in fs], lat)
    check(failures, stn_rho > 0.8,
          f"ground-antenna contention orders the outcome "
          f"(Spearman {stn_rho:+.2f})")
    check(failures, sat_rho < -0.6,
          f"spacecraft-antenna contention orders it INVERSELY "
          f"(Spearman {sat_rho:+.2f}): being busy downlinking is not a cost")
    check(failures, table[2]["station_busy"] < table[5]["station_busy"],
          f"F=2 provokes less ground-antenna contention than F=5 "
          f"({100*table[2]['station_busy']:.1f}% vs "
          f"{100*table[5]['station_busy']:.1f}%), which is the answer")

    shared2, seps2 = phase_sharing(2)
    check(failures, shared2 > 0 and all(abs(s - 180.0) < 1e-6 for s in seps2),
          f"every co-phased pair under F=2 is exactly 180 deg apart in RAAN "
          f"({shared2} pairs), so phase clustering is not visibility "
          f"clustering")

    print("\n" + "=" * 78)
    if failures:
        print(f"FAILED: {len(failures)} check(s)")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

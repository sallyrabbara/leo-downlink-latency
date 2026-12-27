"""
Reproduce every number this repository publishes, from a clean run.

The README quotes about fifty figures across five tables. Until now nothing
checked them. `run_study.py` prints its own results and CI saved them as an
artifact, but no one compared those results to what the README claims, so the
two could drift apart silently and the first person to notice would be a
reader who tried to reproduce something and failed.

This script closes that. Every published figure is listed below as data, next
to the section of the README it appears in, and checked against a live
simulation that reuses `run_study.run_case` -- the study's own entry point,
not a copy of it. If the model changes and a published number moves, this
exits non-zero and CI goes red.

One finding came out of writing it, and it is the reason the stranded column
now appears in the study output as well. The headline table reported
`dropped` only. At twelve spacecraft that column reads 0.0%, which looks like
a system losing nothing. In fact 517 of 3,252 scenes never reach the ground
in the simulated window; they are simply still onboard when the run ends.
Reporting drops without strandings understates loss by the entire backlog.

Run with:

    python verify.py

Exits non-zero if anything fails to reproduce.
"""

from __future__ import annotations

import math
import sys

from downlink import Acquisition, Contact, LinkModel, simulate
from orbits import GroundStation, Pass
from run_study import POLAR_ONLY, run_case
from orbits import DEFAULT_NETWORK

# --------------------------------------------------------------------------
# Everything the README asserts, transcribed. Keep these in step with the
# prose: that is the whole point of the file.
# --------------------------------------------------------------------------

# "Constellation size and delivery latency": sats -> (median, p95, passes,
# used, lost). Latencies are minutes as the README rounds them.
SIZE_SWEEP = {
    1:  (87, 164, 146, 108, 38),
    2:  (75, 162, 285, 211, 74),
    4:  (73, 162, 570, 422, 148),
    6:  (93, 174, 856, 605, 251),
    8:  (148, 262, 1148, 771, 377),
    12: (371, 672, 1712, 910, 802),
}

# "What the median leaves out": sats -> (acquired, downlinked, stranded).
STRANDING = {
    1:  (271, 268, 3),
    6:  (1626, 1598, 28),
    12: (3252, 2735, 517),
}

# "Onboard storage": scenes per orbit -> (median, p95, dropped %).
TASKING_SWEEP = {
    2:  (31, 83, 0.0),
    4:  (42, 115, 0.0),
    6:  (93, 174, 0.0),
    8:  (458, 787, 1.5),
    10: (736, 976, 20.5),
    14: (856, 1006, 43.0),
}

# "Station coverage": median latency in minutes, three stations vs six.
NETWORK_MEDIANS = {"polar only": 117, "polar + mid-latitude": 93}
NETWORK_CONTACT_HOURS_GAINED = 4.0

# "Replay incident": the earliest possible delivery of a 1 GB image when
# contact opens at 20 s and the link runs at 800 Mb/s.
REPLAY_EARLIEST_DELIVERY_S = 30.0


def minutes(seconds: float) -> float:
    return seconds / 60.0


def check(failures: list[str], ok: bool, description: str) -> None:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    failures: list[str] = []

    print("=" * 70)
    print("Reproducing every published number from a clean run")
    print("=" * 70)

    # ----------------------------------------------------------------- [1]
    print("\n[1] Constellation size and delivery latency")
    size_results = {}
    for n_sats in sorted(SIZE_SWEEP):
        res, passes, contacts, rejected = run_case(n_sats, DEFAULT_NETWORK)
        size_results[n_sats] = res
        median, p95, n_passes, used, lost = SIZE_SWEEP[n_sats]
        got = (
            round(minutes(res.percentile(0.5))),
            round(minutes(res.percentile(0.95))),
            len(passes),
            len(contacts),
            len(rejected),
        )
        check(failures, got == (median, p95, n_passes, used, lost),
              f"{n_sats:2d} sats: median {got[0]} min, p95 {got[1]} min, "
              f"{got[2]} passes, {got[3]} used, {got[4]} lost")

    # ----------------------------------------------------------------- [2]
    print("\n[2] What the median leaves out")
    for n_sats in sorted(STRANDING):
        res = size_results[n_sats]
        acquired, downlinked, stranded = STRANDING[n_sats]
        got = (res.acquired, res.downlinked, res.stranded)
        check(failures, got == (acquired, downlinked, stranded),
              f"{n_sats:2d} sats: {got[0]} acquired, {got[1]} downlinked, "
              f"{got[2]} stranded ({100 * got[2] / got[0]:.1f}%)")

    # Every acquisition must end in exactly one of three states. If this
    # identity fails the accounting has a leak and no latency figure above
    # can be trusted.
    print("\n    conservation: acquired == downlinked + dropped + stranded")
    for n_sats, res in sorted(size_results.items()):
        total = res.downlinked + res.dropped + res.stranded
        check(failures, res.acquired == total,
              f"{n_sats:2d} sats: {res.acquired} == {res.downlinked} + "
              f"{res.dropped} + {res.stranded}")

    # ----------------------------------------------------------------- [3]
    print("\n[3] Onboard storage: tasking load sweep at 6 satellites")
    for scenes in sorted(TASKING_SWEEP):
        if scenes == 6:
            res = size_results[6]
        else:
            res, _, _, _ = run_case(6, DEFAULT_NETWORK, scenes_per_orbit=scenes)
        median, p95, dropped_pct = TASKING_SWEEP[scenes]
        got_dropped = 100.0 * res.dropped / max(res.acquired, 1)
        ok = (round(minutes(res.percentile(0.5))) == median
              and round(minutes(res.percentile(0.95))) == p95
              and abs(got_dropped - dropped_pct) < 0.05)
        check(failures, ok,
              f"{scenes:2d} scenes/orbit: median "
              f"{round(minutes(res.percentile(0.5)))} min, p95 "
              f"{round(minutes(res.percentile(0.95)))} min, "
              f"{got_dropped:.1f}% dropped")

    # ----------------------------------------------------------------- [4]
    print("\n[4] Station coverage: three stations versus six")
    polar, _, _, _ = run_case(6, POLAR_ONLY)
    full = size_results[6]
    got_polar = round(minutes(polar.percentile(0.5)))
    got_full = round(minutes(full.percentile(0.5)))
    check(failures, got_polar == NETWORK_MEDIANS["polar only"],
          f"polar only: median {got_polar} min")
    check(failures, got_full == NETWORK_MEDIANS["polar + mid-latitude"],
          f"polar + mid-latitude: median {got_full} min")
    gained = (full.contact_seconds - polar.contact_seconds) / 3600.0
    check(failures, abs(gained - NETWORK_CONTACT_HOURS_GAINED) < 0.5,
          f"adding three sites gained {gained:.1f} contact-hours")

    # ----------------------------------------------------------------- [5]
    print("\n[5] Replay incident: the defect that started this repository")
    station = GroundStation("TEST", 0.0, 0.0, downlink_rate_mbps=800.0)
    plan = [Acquisition(satellite=0, time_s=0.0, size_gb=1.0)]
    window = Pass(0, station.name, 20.0, 35.0, 90.0, 550.0)
    replayed = simulate(plan, [Contact(window, 20.0, 35.0)],
                        {station.name: station}, LinkModel(), storage_gb=2.0)
    check(failures, replayed.latencies_s == [REPLAY_EARLIEST_DELIVERY_S],
          f"a 1 GB image over an 800 Mb/s link opening at 20 s is delivered "
          f"at {replayed.latencies_s[0]:.0f} s, not 20 s")

    # ----------------------------------------------------------------- [6]
    print("\n[6] A median computed over survivors is not a median over scenes")
    worst = size_results[12]
    observed = len(worst.latencies_s)
    check(failures, observed == worst.downlinked,
          f"at 12 sats the median is computed over {observed} delivered "
          f"scenes, not all {worst.acquired} acquired")
    check(failures, worst.stranded > 0 and worst.dropped == 0,
          f"and {worst.stranded} scenes are lost to stranding with "
          f"{worst.dropped} dropped, so a drop-only report reads 0.0%")

    print("\n" + "=" * 70)
    if failures:
        print(f"FAILED: {len(failures)} check(s) did not reproduce")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("Every published number reproduced.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

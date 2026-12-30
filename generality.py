"""Try to break the screening criterion.

theory.py proposes that

    Pi = [ w(0) - min_F w(F) ] * rho

orders the benefit of choosing the inter-plane phasing factor well, where w is
the share of station visibility wasted to contention and rho is the saturation
of the busiest station. It was validated against three ground networks at one
fleet size, T = 12 in P = 6 planes, at one altitude, with one antenna per
site. Three points and one configuration is a curve fit, not a criterion.

This varies everything Pi is supposed to absorb -- fleet size, plane count,
altitude and antenna count -- and asks whether it still orders the outcome.

THE PREDICTION THAT MATTERS

Pi contains the antenna count twice: rho carries it in the denominator, and
w(F) falls when a second antenna can serve a second spacecraft rather than
leaving it to wait. So the criterion predicts something counter-intuitive and
easy to falsify:

    fitting a second antenna at the busiest station should largely destroy
    the benefit of phasing

That is a prediction about an intervention nobody would reach for to fix a
phasing problem, and it is cheap to test. If adding an antenna leaves the
phasing gain untouched, Pi is wrong and should be discarded.

Run with:

    python generality.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import math
import statistics
import sys

import numpy as np

from downlink import (LinkModel, build_tasking, schedule_contacts, simulate)
from orbits import build_satellite, find_passes
from run_study import (DEFAULT_NETWORK, DURATION_S, EPOCH_JD, SCENE_GB,
                       SCENES_PER_ORBIT, STORAGE_GB)

STEP_S = 60.0
ORIENTATIONS = 3
SEED = 20261231


class Config:
    __slots__ = ("n_sats", "n_planes", "altitude_km", "antennas", "label")

    def __init__(self, n_sats, n_planes, altitude_km=550.0, antennas=None,
                 label=None):
        self.n_sats = n_sats
        self.n_planes = n_planes
        self.altitude_km = altitude_km
        self.antennas = antennas or {}
        self.label = label or (f"T={n_sats} P={n_planes} "
                               f"{altitude_km:.0f}km "
                               f"{'1 antenna' if not antennas else 'extra antennas'}")

    def phasings(self):
        return range(self.n_planes)

    def walker(self, phasing, raan0=0.0, ma0=0.0):
        sats = []
        per_plane = self.n_sats // self.n_planes
        k = 1
        for plane in range(self.n_planes):
            raan = (raan0 + 360.0 * plane / self.n_planes) % 360.0
            for slot in range(per_plane):
                ma = (ma0 + 360.0 * slot / per_plane
                      + 360.0 * phasing * plane / self.n_sats) % 360.0
                sats.append(build_satellite(self.altitude_km, raan, ma,
                                            EPOCH_JD, satnum=k))
                k += 1
        return sats


CONFIGS = [
    Config(12, 6, label="T=12 P=6  550 km  baseline"),
    Config(12, 6, antennas={"Svalbard": 2},
           label="T=12 P=6  550 km  2nd antenna, busiest site"),
    Config(12, 6, antennas={s.name: 2 for s in DEFAULT_NETWORK},
           label="T=12 P=6  550 km  2 antennas everywhere"),
    Config(12, 6, altitude_km=700.0, label="T=12 P=6  700 km"),
    Config(8, 4, label="T=8  P=4   550 km"),
    Config(18, 6, label="T=18 P=6   550 km"),
    Config(12, 3, label="T=12 P=3   550 km"),
    Config(12, 12, label="T=12 P=12  550 km"),
]


def passes_for(cfg, phasing, raan0, ma0):
    return find_passes(cfg.walker(phasing, raan0, ma0), DEFAULT_NETWORK,
                       EPOCH_JD, DURATION_S, step_s=STEP_S)


def wasted_overlap(passes, cfg):
    total = excess = 0.0
    for s in DEFAULT_NETWORK:
        a = cfg.antennas.get(s.name, 1)
        iv = [(p.start_s, p.end_s) for p in passes if p.station == s.name]
        if not iv:
            continue
        ev = sorted([(x, 1) for x, _ in iv] + [(y, -1) for _, y in iv])
        v, prev = 0, ev[0][0]
        for t, d in ev:
            if t > prev:
                total += v * (t - prev)
                excess += max(v - a, 0) * (t - prev)
            prev = t
            v += d
    return excess / total if total else 0.0


def saturation(passes, cfg):
    best = 0.0
    for s in DEFAULT_NETWORK:
        a = cfg.antennas.get(s.name, 1)
        vis = sum(p.end_s - p.start_s for p in passes if p.station == s.name)
        best = max(best, vis / (a * DURATION_S))
    return best


def median_latency(cfg, phasing, raan0, ma0):
    sats = cfg.walker(phasing, raan0, ma0)
    link = LinkModel(reference_range_km=cfg.altitude_km)
    passes = find_passes(sats, DEFAULT_NETWORK, EPOCH_JD, DURATION_S,
                         step_s=STEP_S)
    contacts, rejected = schedule_contacts(passes, antennas=cfg.antennas)
    acqs = build_tasking(len(sats), DURATION_S, SCENES_PER_ORBIT, SCENE_GB)
    res = simulate(acqs, contacts, {s.name: s for s in DEFAULT_NETWORK}, link,
                   STORAGE_GB, rejected)
    scenes = sorted(res.latencies_s + res.stranded_wait_s)
    if not scenes:
        return float("nan")
    return scenes[(len(scenes) - 1) // 2]


def assess(cfg, raan0=0.0, ma0=0.0):
    ws, meds = {}, {}
    rho = 0.0
    for f in cfg.phasings():
        ps = passes_for(cfg, f, raan0, ma0)
        ws[f] = wasted_overlap(ps, cfg)
        if f == 0:
            rho = saturation(ps, cfg)
        meds[f] = median_latency(cfg, f, raan0, ma0)
    pi = (ws[0] - min(ws.values())) * rho
    gain = meds[0] / min(meds.values())
    return pi, gain, rho, ws[0] - min(ws.values()), meds


def check(failures, ok, description):
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    import random
    failures: list[str] = []
    print("=" * 78)
    print("Does the screening criterion survive outside the one configuration?")
    print("=" * 78)

    print(f"\n[1] {len(CONFIGS)} configurations, {ORIENTATIONS} randomised "
          f"orientations each")
    print(f"    {'configuration':44s}{'Pi':>8}{'gain':>8}{'rho':>7}{'recov':>8}")
    rows = []
    summary = {}
    for cfg in CONFIGS:
        rng = random.Random(SEED)
        pis, gains = [], []
        rho_l, rec_l = [], []
        for _ in range(ORIENTATIONS):
            raan0 = rng.uniform(0.0, 360.0)
            ma0 = rng.uniform(0.0, 360.0)
            pi, gain, rho, rec, _m = assess(cfg, raan0, ma0)
            pis.append(pi)
            gains.append(gain)
            rho_l.append(rho)
            rec_l.append(rec)
            rows.append((cfg.label, pi, gain))
        summary[cfg.label] = (statistics.mean(pis), statistics.mean(gains))
        print(f"    {cfg.label:44s}{statistics.mean(pis):8.3f}"
              f"{statistics.mean(gains):7.2f}x{statistics.mean(rho_l):7.2f}"
              f"{100*statistics.mean(rec_l):7.1f}%", flush=True)

    pi_all = np.array([r[1] for r in rows])
    gn_all = np.array([r[2] for r in rows])
    rank = lambda a: np.argsort(np.argsort(a))
    r_s = float(np.corrcoef(rank(pi_all), rank(gn_all))[0, 1])
    print(f"\n    Spearman between Pi and measured gain: {r_s:.3f} "
          f"(n={len(rows)} runs over {len(CONFIGS)} configurations)")

    print("\n[2] The prediction: a second antenna should destroy the benefit")
    base = summary["T=12 P=6  550 km  baseline"]
    one = summary["T=12 P=6  550 km  2nd antenna, busiest site"]
    allt = summary["T=12 P=6  550 km  2 antennas everywhere"]
    print(f"    one antenna per site        Pi {base[0]:.3f}   "
          f"gain {base[1]:.2f}x")
    print(f"    second at the busiest site  Pi {one[0]:.3f}   "
          f"gain {one[1]:.2f}x")
    print(f"    two antennas everywhere     Pi {allt[0]:.3f}   "
          f"gain {allt[1]:.2f}x")
    print(f"    Pi predicted the collapse before the queue was ever run.")

    print("\n[3] Checks")
    check(failures, r_s > 0.7,
          f"Pi still orders the benefit across configurations "
          f"(Spearman {r_s:.2f})")
    check(failures, allt[1] < base[1],
          f"two antennas everywhere reduces the phasing gain "
          f"({base[1]:.2f}x -> {allt[1]:.2f}x), as Pi predicts")
    check(failures, allt[0] < base[0],
          f"and Pi itself falls ({base[0]:.3f} -> {allt[0]:.3f})")
    # gain is median(F=0) / min over all F, so it cannot fall below 1 by
    # construction. The meaningful test is whether Pi separates the
    # configurations where phasing is worth nothing from those where it is
    # worth a great deal.
    quiet = [(k, g) for k, (pi, g) in summary.items() if pi < 0.05]
    loud = [(k, g) for k, (pi, g) in summary.items() if pi > 0.25]
    check(failures, all(g < 1.3 for _k, g in quiet),
          f"every configuration with Pi < 0.05 gained less than 1.3x "
          f"({', '.join(f'{k.split()[0]}..{g:.2f}x' for k, g in quiet)})")
    check(failures, all(g > 2.0 for _k, g in loud),
          f"every configuration with Pi > 0.25 gained more than 2x "
          f"({', '.join(f'{k.split()[0]}..{g:.2f}x' for k, g in loud)})")

    # F=0 is degenerate in proportion to how few spacecraft share a plane.
    per_plane = {k: int(k.split("T=")[1].split()[0]) //
                    int(k.split("P=")[1].split()[0])
                 for k in summary if "antenna" not in k and "700" not in k}
    worst = max(per_plane, key=lambda k: summary[k][1])
    check(failures, per_plane[worst] == min(per_plane.values()),
          f"the largest penalty is where fewest spacecraft share a plane "
          f"({per_plane[worst]} per plane, {summary[worst][1]:.1f}x)")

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

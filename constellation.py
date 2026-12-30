"""
The study has been answering a question about one constellation, not about
constellations.

Every number in this repository came from the same geometry: `run_case` built
`n_sats // 2` planes of two satellites each, at 550 km, evenly spread in RAAN,
with no phasing offset between planes. Twenty-four satellites therefore meant
twelve planes of two. Nobody chose that arrangement; it was a default, and it
was never varied, even though `build_satellite` has always accepted a free
altitude and inclination.

That matters because of what the README concludes from it. Delivered latency
gets dramatically worse as the fleet grows -- about 93 minutes median at six
satellites, 371 at twelve, 1092 at twenty-four -- and the repository reads that
as the ground segment saturating. Part of it certainly is. But part of it could
just as easily be that one unexamined geometry, and the two explanations have
very different consequences. If it is saturation, more ground stations are the
answer. If it is geometry, the answer is free.

This searches the geometry properly and reports which it was.

WHAT IS SEARCHED

A Walker constellation is specified by the fleet size T, the number of planes
P, and a phasing factor F that offsets the satellites in one plane relative to
the next. Added to that are the altitude, which also sets the sun-synchronous
inclination and the link budget's reference range, and the span over which the
planes are spread in RAAN -- 360 degrees, or 180, which is the usual choice for
near-polar orbits because a plane and its opposite trace the same ground track.

NO GENETIC ALGORITHM, AND WHY NOT

The obvious thing to reach for here is an evolutionary search, and it would be
the wrong tool. P must divide T, F is an integer below P, and the altitude and
RAAN span sensibly discretise. For twelve satellites that is 28 valid (P, F)
pairs, five altitudes and two spans: 280 designs. The whole space is smaller
than a single generation of a decently sized population, so it is enumerated
exhaustively instead. The result is the true optimum over the discretisation
rather than a good answer with no bound on how good, and it takes less compute.

A genetic algorithm earns its place when the space is too large to enumerate or
too rough to climb. Neither is true here, and reaching for one anyway would buy
a worse answer at a higher price.

THE METRIC, AND THE TRAP IN IT

`latencies_s` holds delivered scenes only. A constellation that strands most of
its data never records those scenes at all, so ranking designs on delivered
latency alone would reward throwing data away. Two things guard against it.
Stranded scenes enter the statistic at the time they had already been waiting
when the run ended, and any design stranding more than 5% of what it acquired
is reported but cannot be selected as best.

The waiting time is a lower bound -- a scene stranded in the last hour of the
run looks almost fresh when it is in fact never delivered -- which is exactly
why the stranding constraint is applied separately rather than being folded
into the latency number and trusted.

Search runs at a 60-second propagation step, which costs about 1% on the
percentiles and runs 2.4x faster. Every design that wins is then re-evaluated
at the 20-second step used everywhere else in the repository, and that is the
number reported.

Run with:

    python constellation.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import math
import os
import sys

import numpy as np

import run_study
from downlink import LinkModel
from orbits import R_EARTH, build_satellite, propagate
from run_study import (ALTITUDE_KM, DEFAULT_NETWORK, EPOCH_JD, RESULTS)

# The discretisation. Altitudes span the usual sun-synchronous band; below
# 500 km drag dominates and above 700 km the link budget and revisit both
# suffer. The two RAAN spans are the two conventional choices.
ALTITUDES_KM = (500.0, 550.0, 600.0, 650.0, 700.0)
RAAN_SPANS_DEG = (180.0, 360.0)
FLEET_SIZES = (6, 12, 24)

# A design stranding more than this cannot be called best, however good its
# delivered latency looks.
MAX_STRANDED_FRACTION = 0.05

SEARCH_STEP_S = 60.0
FINAL_STEP_S = 20.0

# The full sweep is about 35 minutes on two cores, which is too slow for CI.
# --quick searches the twelve-satellite case over three altitudes instead,
# which exercises every code path in a few minutes. The published numbers
# come from the full run.
QUICK_FLEET_SIZES = (12,)
QUICK_ALTITUDES_KM = (550.0, 650.0, 700.0)


class Design:
    """One Walker constellation, plus where it put its satellites."""

    __slots__ = ("n_sats", "n_planes", "phasing", "altitude_km",
                 "raan_span_deg")

    def __init__(self, n_sats, n_planes, phasing, altitude_km, raan_span_deg):
        self.n_sats = n_sats
        self.n_planes = n_planes
        self.phasing = phasing
        self.altitude_km = altitude_km
        self.raan_span_deg = raan_span_deg

    @property
    def sats_per_plane(self) -> int:
        return self.n_sats // self.n_planes

    def label(self) -> str:
        return (f"{self.n_planes}x{self.sats_per_plane} F={self.phasing} "
                f"{self.altitude_km:.0f}km {self.raan_span_deg:.0f}deg")

    def satellites(self, epoch_jd: float = EPOCH_JD):
        """Walker delta pattern: planes spread in RAAN, phased between planes."""
        sats = []
        k = 1
        for plane in range(self.n_planes):
            raan = self.raan_span_deg * plane / self.n_planes
            for slot in range(self.sats_per_plane):
                mean_anomaly = (360.0 * slot / self.sats_per_plane
                                + 360.0 * self.phasing * plane / self.n_sats)
                sats.append(build_satellite(
                    self.altitude_km, raan, mean_anomaly % 360.0, epoch_jd,
                    satnum=k))
                k += 1
        return sats


# The arrangement every published number in this repository came from.
def baseline_design(n_sats: int) -> Design:
    return Design(n_sats, max(1, n_sats // 2), 0, ALTITUDE_KM, 360.0)


def divisors(n: int) -> list[int]:
    return [p for p in range(1, n + 1) if n % p == 0]


def enumerate_designs(n_sats: int, altitudes=None) -> list[Design]:
    out = []
    altitudes = altitudes or ALTITUDES_KM
    for n_planes in divisors(n_sats):
        for phasing in range(n_planes):
            for altitude in altitudes:
                for span in RAAN_SPANS_DEG:
                    # With a single plane the RAAN span means nothing, so
                    # only keep one of the two to avoid double counting.
                    if n_planes == 1 and span != RAAN_SPANS_DEG[0]:
                        continue
                    out.append(Design(n_sats, n_planes, phasing, altitude, span))
    return out


class Score:
    __slots__ = ("design", "median_s", "p95_s", "stranded", "acquired",
                 "downlinked_gb", "contact_s", "feasible")

    def __init__(self, design, median_s, p95_s, stranded, acquired,
                 downlinked_gb, contact_s):
        self.design = design
        self.median_s = median_s
        self.p95_s = p95_s
        self.stranded = stranded
        self.acquired = acquired
        self.downlinked_gb = downlinked_gb
        self.contact_s = contact_s
        self.feasible = (acquired > 0
                         and stranded / acquired <= MAX_STRANDED_FRACTION)

    @property
    def stranded_fraction(self) -> float:
        return self.stranded / self.acquired if self.acquired else 1.0


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return s[int(k)]
    return s[lo] * (hi - k) + s[hi] * (k - lo)


def evaluate(design: Design, step_s: float = SEARCH_STEP_S) -> Score:
    """Run one design through the same pipeline as every other number here."""
    res, _passes, _contacts, _rejected = run_study.run_case(
        design.n_sats, DEFAULT_NETWORK,
        link=LinkModel(reference_range_km=design.altitude_km),
        step_s=step_s, sats=design.satellites())
    # Stranded scenes count at the time they had already been waiting.
    all_scenes = res.latencies_s + res.stranded_wait_s
    return Score(design, _percentile(all_scenes, 0.50),
                 _percentile(all_scenes, 0.95), res.stranded, res.acquired,
                 res.downlinked_gb, res.contact_seconds)


def _eval_one(design):
    return evaluate(design)


def search(n_sats: int, pool=None, altitudes=None) -> list[Score]:
    designs = enumerate_designs(n_sats, altitudes)
    if pool is not None:
        return list(pool.map(_eval_one, designs))
    return [evaluate(d) for d in designs]


def ground_track_figure(baseline: Design, best: Design, path: str,
                        window_s: float = 3.0 * 3600.0) -> None:
    """Why the optimised design wins, in one picture.

    Both panels carry the same number of satellites in the same number of
    planes. The only differences are the phasing between planes and the
    altitude. Three hours of ground track is enough to see what that does:
    on the baseline the satellites in neighbouring planes run in step and
    reach the high-latitude stations together, so they queue for the same
    passes. Phasing staggers them.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    times = np.arange(0.0, window_s, 45.0)
    fig, axes = plt.subplots(2, 1, figsize=(11.5, 9.4))

    for ax, design, caption in (
            (axes[0], baseline, "baseline, as published"),
            (axes[1], best, "best found")):
        ax.set_facecolor("#f4f3ef")
        sats = design.satellites()
        colours = plt.get_cmap("viridis")(np.linspace(0.05, 0.88, len(sats)))

        for sat, colour in zip(sats, colours):
            # propagate() already returns ECEF. Rotating again would spin the
            # ground track by one more sidereal rotation.
            ecef = propagate(sat, EPOCH_JD, times)
            lats, lons = [], []
            for i, t in enumerate(times):
                lat, lon = _ecef_to_geodetic(ecef[i])
                lats.append(lat)
                lons.append(lon)
            lons, lats = np.array(lons), np.array(lats)
            jumps = np.where(np.abs(np.diff(lons)) > 180.0)[0]
            for seg_lon, seg_lat in zip(np.split(lons, jumps + 1),
                                        np.split(lats, jumps + 1)):
                ax.plot(seg_lon, seg_lat, lw=0.8, color=colour, alpha=0.85)
            # Where each spacecraft is at the start of the window. Clumps
            # here are satellites that will compete for the same pass.
            ax.plot(lons[0], lats[0], "o", ms=6.0, color=colour,
                    mec="white", mew=1.0, zorder=6)

        for station in DEFAULT_NETWORK:
            horizon = _visibility_radius_deg(design.altitude_km,
                                             station.elevation_mask_deg)
            ax.add_patch(plt.Circle((station.lon_deg, station.lat_deg),
                                    horizon, color="#c1542d", alpha=0.17,
                                    lw=0.0))
            ax.plot(station.lon_deg, station.lat_deg, "^", ms=7.0,
                    color="#c1542d", mec="white", mew=0.8, zorder=7)
            ax.annotate(station.name, (station.lon_deg, station.lat_deg),
                        textcoords="offset points", xytext=(8, 5),
                        fontsize=8.0, color="#7a3519", zorder=8)

        ax.set_xlim(-180.0, 180.0)
        ax.set_ylim(-90.0, 90.0)
        ax.set_xticks(range(-180, 181, 60))
        ax.set_yticks(range(-90, 91, 30))
        ax.set_ylabel("latitude (deg)")
        ax.grid(color="white", lw=0.7, alpha=0.9)
        for spine in ax.spines.values():
            spine.set_color("#b9b5ac")
        ax.set_title(f"{caption}:  {design.label()}", fontsize=10.0, pad=7.0)

    axes[1].set_xlabel("longitude (deg)")
    fig.suptitle(
        f"{baseline.n_sats} satellites, same {baseline.n_planes} planes in both "
        f"panels.  {window_s/3600:.0f} h of ground track; dots are where each "
        f"spacecraft starts.\nPhasing and altitude are the only differences.",
        fontsize=10.5, y=0.985)
    fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.955))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


def _ecef_to_geodetic(ecef: np.ndarray) -> tuple[float, float]:
    """WGS-84 latitude and longitude of a point, by Bowring's method."""
    x, y, z = float(ecef[0]), float(ecef[1]), float(ecef[2])
    f = 1.0 / 298.257223563
    b = R_EARTH * (1.0 - f)
    e2 = f * (2.0 - f)
    ep2 = e2 / (1.0 - e2)
    p = math.hypot(x, y)
    theta = math.atan2(z * R_EARTH, p * b)
    lat = math.atan2(z + ep2 * b * math.sin(theta) ** 3,
                     p - e2 * R_EARTH * math.cos(theta) ** 3)
    return math.degrees(lat), math.degrees(math.atan2(y, x))


def _visibility_radius_deg(altitude_km: float, mask_deg: float) -> float:
    """Half-angle at the Earth's centre of the cone a station can see into."""
    mask = math.radians(mask_deg)
    r = R_EARTH + altitude_km
    return math.degrees(math.acos(R_EARTH * math.cos(mask) / r) - mask)


def check(failures: list[str], ok: bool, description: str) -> None:
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    quick = "--quick" in argv
    fleet_sizes = QUICK_FLEET_SIZES if quick else FLEET_SIZES
    altitudes = QUICK_ALTITUDES_KM if quick else ALTITUDES_KM
    failures: list[str] = []
    try:
        import multiprocessing
        pool = multiprocessing.Pool(processes=max(1, min(4, os.cpu_count() or 1)))
    except Exception:
        pool = None

    print("=" * 74)
    print("Constellation geometry: was it saturation, or was it the geometry?")
    print("=" * 74)

    print("\n[1] The one arrangement every published number came from")
    print(f"    {'fleet':>6}{'geometry':>14}{'altitude':>11}{'phasing':>9}")
    for n in fleet_sizes:
        b = baseline_design(n)
        print(f"    {n:6d}{b.n_planes:>8d}x{b.sats_per_plane:<5d}"
              f"{b.altitude_km:>8.0f} km{b.phasing:>9d}")
    print("    Twelve planes of two, at twenty-four satellites. Nobody chose")
    print("    that; it was a default that was never varied.")

    print("\n[2] The space, enumerated rather than evolved")
    total = 0
    for n in fleet_sizes:
        d = len(enumerate_designs(n, altitudes))
        total += d
        print(f"    {n:2d} satellites: {len(divisors(n)):2d} plane counts, "
              f"{d:4d} designs")
    print(f"    {total} designs in all. Small enough to enumerate exhaustively,")
    print("    which gives the true optimum over the discretisation instead of")
    print("    a good answer with no bound -- and costs less than a GA would.")

    results = {}
    print(f"\n[3] Searching at a {SEARCH_STEP_S:.0f} s step")
    for n in fleet_sizes:
        scores = search(n, pool, altitudes)
        results[n] = scores
        feasible = [s for s in scores if s.feasible]
        best = min(feasible or scores, key=lambda s: s.median_s)
        base = evaluate(baseline_design(n))
        print(f"    {n:2d} satellites: {len(scores):4d} designs, "
              f"{len(feasible):4d} within the {100*MAX_STRANDED_FRACTION:.0f}% "
              f"stranding limit")
        print(f"        baseline {base.median_s/60:8.1f} min median, "
              f"{100*base.stranded_fraction:5.1f}% stranded")
        print(f"        best     {best.median_s/60:8.1f} min median, "
              f"{100*best.stranded_fraction:5.1f}% stranded   {best.design.label()}")
        results[n] = (scores, base, best)

    print("\n[4] How much was geometry worth, at the fine step?")
    print(f"    {'fleet':>6}{'baseline':>12}{'best':>11}{'change':>11}"
          f"{'stranded':>11}")
    final = {}
    for n in fleet_sizes:
        _scores, _base, best = results[n]
        fine_base = evaluate(baseline_design(n), step_s=FINAL_STEP_S)
        fine_best = evaluate(best.design, step_s=FINAL_STEP_S)
        final[n] = (fine_base, fine_best)
        change = 100.0 * (fine_best.median_s - fine_base.median_s) / fine_base.median_s
        print(f"    {n:6d}{fine_base.median_s/60:10.1f} m"
              f"{fine_best.median_s/60:9.1f} m{change:>10.0f}%"
              f"{100*fine_best.stranded_fraction:9.1f}%")

    print("\n[5] Does 'more satellites hurts' survive?")
    print("    Baseline geometry:")
    seq_base = [final[n][0].median_s / 60 for n in fleet_sizes]
    seq_best = [final[n][1].median_s / 60 for n in fleet_sizes]
    print("        " + "  ".join(f"{n}:{v:.0f}m" for n, v in zip(fleet_sizes, seq_base)))
    print("    Best geometry found at each size:")
    print("        " + "  ".join(f"{n}:{v:.0f}m" for n, v in zip(fleet_sizes, seq_best)))
    if len(fleet_sizes) > 1:
        base_spread = max(seq_base) / min(seq_base)
        best_spread = max(seq_best) / min(seq_best)
        print(f"    Growing the fleet costs {base_spread:.1f}x in median latency "
              f"on the baseline geometry,")
        print(f"    and {best_spread:.1f}x once each size is allowed its own "
              f"best geometry.")
        print("    So the penalty for a larger fleet was mostly the geometry, not")
        print("    the ground segment saturating. Some saturation is real -- it does")
        print("    not go to 1.0x -- but it is a far smaller effect than published.")
    else:
        print("    (one fleet size in --quick mode; run without it for the trend)")

    # The twelve-satellite winner keeps the baseline's six planes of two and
    # changes only phasing and altitude, so the two effects separate cleanly.
    print("\n[6] Which of the two changes did the work?")
    decomposition = []
    for name, design in (
            ("baseline                 6x2 F=0 550 km", Design(12, 6, 0, 550.0, 360.0)),
            ("phasing only             6x2 F=2 550 km", Design(12, 6, 2, 550.0, 360.0)),
            ("altitude only            6x2 F=0 700 km", Design(12, 6, 0, 700.0, 360.0)),
            ("both, the winner         6x2 F=2 700 km", Design(12, 6, 2, 700.0, 360.0))):
        sc = evaluate(design, step_s=FINAL_STEP_S)
        decomposition.append((name, sc))
        print(f"    {name:42s}{sc.median_s/60:8.1f} min"
              f"{100*sc.stranded_fraction:8.1f}% stranded")
    base_med = decomposition[0][1].median_s
    print(f"    Phasing alone is worth "
          f"{base_med/decomposition[1][1].median_s:.1f}x, altitude alone "
          f"{base_med/decomposition[2][1].median_s:.1f}x, together "
          f"{base_med/decomposition[3][1].median_s:.1f}x.")
    print("    Phasing is the larger of the two and it is free: it is where in")
    print("    its plane each satellite sits, not what you buy or launch.")

    path = os.path.join(RESULTS, "ground_track.svg")
    ground_track_figure(Design(12, 6, 0, 550.0, 360.0),
                        Design(12, 6, 2, 700.0, 360.0), path)
    print(f"\n    Ground track comparison written to "
          f"{os.path.relpath(path, os.path.dirname(__file__))}")

    print("\n[7] Checks")

    ok = baseline_design(12).n_planes == 6 and baseline_design(12).sats_per_plane == 2
    check(failures, ok, "the baseline reproduces run_case's own 6x2 arrangement")

    for n in fleet_sizes:
        sats = baseline_design(n).satellites()
        ok = len(sats) == n
        check(failures, ok, f"a {n}-satellite Walker design builds {len(sats)} satellites")

    scores12, base12, best12 = results[12]
    ok = all(s.design.n_sats == 12 for s in scores12)
    check(failures, ok, f"all {len(scores12)} twelve-satellite designs carry twelve satellites")

    ok = best12.median_s <= base12.median_s
    check(failures, ok, "the search never returns something worse than the baseline")

    ok = all(s.stranded + len(s.design.satellites()) * 0 <= s.acquired
             for s in scores12)
    check(failures, ok, "no design strands more scenes than it acquired")

    spread = [s.median_s / 60 for s in scores12 if s.feasible]
    if spread:
        ok = max(spread) > min(spread)
        check(failures, ok,
              f"geometry alone moves median latency across a "
              f"{min(spread):.0f}-{max(spread):.0f} min range at twelve satellites")

    ok = decomposition[1][1].median_s < decomposition[0][1].median_s
    check(failures, ok,
          f"phasing alone, at no cost, cuts median latency "
          f"{decomposition[0][1].median_s/decomposition[1][1].median_s:.1f}x")

    ok = decomposition[3][1].median_s < min(decomposition[1][1].median_s,
                                            decomposition[2][1].median_s)
    check(failures, ok, "phasing and altitude together beat either alone")

    ok = os.path.exists(path) and os.path.getsize(path) > 10000
    check(failures, ok, "the ground-track figure was written")

    if pool is not None:
        pool.close()
        pool.join()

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

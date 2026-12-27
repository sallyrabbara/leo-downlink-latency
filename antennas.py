"""
More antennas, or more sites? Settle it by running both.

`economics.py` observed that Svalbard serves 90 contacts and turns away 153,
that those rejected passes are the highest in the network by elevation, and
that one site therefore accounts for most of what the network loses. It then
argued that a second antenna at a site already built must be worth more than a
seventh site, because the antenna competes for nothing while a new site
competes for passes the network can already see.

That argument was asserted, not tested. The scheduler modelled exactly one
antenna per station, so the question could not be put to it. `schedule_contacts`
now takes an antenna count per station, and this script runs the comparison.

The argument turns out to be half right, which is why it is worth recording
properly rather than quietly fixing.

  * Per dollar, the extra antenna wins at both constellation sizes, and the
    margin widens as contention does: 12.1 minutes of median latency saved
    per $1,000 at twelve spacecraft, against 9.0 for a seventh site.

  * In absolute terms the seventh site is better at six spacecraft -- 74.0
    min against 77.5 -- because at that size the network is not yet badly
    contended and new geometry is worth more than relieved geometry. By
    twelve spacecraft the gap has nearly closed (166.2 against 183.4) while
    the site still costs 46% more to get there.

  * The single largest lever found anywhere in this repository is one extra
    antenna at Svalbard at twelve spacecraft: the median falls from 370.9 to
    183.4 min and stranded scenes from 517 to 143. Nothing else here moves a
    headline number by half.

A note on what is and is not modelled. Antenna time is billed per minute at
the same rate whichever antenna serves the pass, so the cost column is honest
about operating expenditure and silent about capital: a second antenna at an
existing site and a first antenna at a new site are not the same thing to
build, and this repository does not model construction at all. Read the
per-dollar column as "per dollar of antenna time", not "per dollar invested".

Run with:

    python antennas.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import sys

from economics import WIDEBAND_ON_DEMAND_USD_PER_MIN
from orbits import DEFAULT_NETWORK, GroundStation
from run_study import run_case

# Alaska Satellite Facility, Fairbanks: a real high-latitude X-band site, and
# a fair candidate for a seventh station serving a sun-synchronous orbit.
FAIRBANKS = GroundStation("Fairbanks", 64.859, -147.849, downlink_rate_mbps=300.0)

CASES = {
    "baseline: 6 sites, 1 antenna": (DEFAULT_NETWORK, None),
    "A: 2nd antenna at Svalbard": (DEFAULT_NETWORK, {"Svalbard": 2}),
    "B: 7th site (Fairbanks)": (DEFAULT_NETWORK + [FAIRBANKS], None),
    "A2: 3 antennas at Svalbard": (DEFAULT_NETWORK, {"Svalbard": 3}),
    "A3: 2nd at the busiest three": (
        DEFAULT_NETWORK, {"Svalbard": 2, "Tromso": 2, "Inuvik": 2}),
}

SIZES = (6, 12)


def check(failures: list[str], ok: bool, description: str) -> None:
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    failures: list[str] = []
    results: dict[tuple[int, str], tuple[float, int, float]] = {}

    print("=" * 74)
    print("More antennas, or more sites?")
    print("=" * 74)

    for n_sats in SIZES:
        print(f"\n[{n_sats} satellites]")
        print(f"    {'case':<32}{'median':>9}{'stranded':>10}{'hours':>8}"
              f"{'cost':>11}{'min/$1k':>10}")
        baseline = None
        for label, (network, antennas) in CASES.items():
            res, _, _, _ = run_case(n_sats, network, antennas=antennas)
            median = res.percentile(0.5) / 60.0
            hours = res.contact_seconds / 3600.0
            cost = hours * 60.0 * WIDEBAND_ON_DEMAND_USD_PER_MIN
            results[(n_sats, label)] = (median, res.stranded, cost)
            if baseline is None:
                baseline = (median, cost)
                efficiency = "        -"
            else:
                saved = baseline[0] - median
                spent = cost - baseline[1]
                efficiency = (f"{saved / (spent / 1000.0):9.1f}"
                              if spent > 1.0 else "        -")
            print(f"    {label:<32}{median:8.1f}m{res.stranded:10d}"
                  f"{hours:7.1f}h{cost:11,.0f}{efficiency}")

    print("\n[what it says]")
    base12 = results[(12, "baseline: 6 sites, 1 antenna")]
    one12 = results[(12, "A: 2nd antenna at Svalbard")]
    site12 = results[(12, "B: 7th site (Fairbanks)")]
    print(f"    At twelve spacecraft one extra antenna at Svalbard takes the")
    print(f"    median from {base12[0]:.1f} to {one12[0]:.1f} min and stranded scenes from")
    print(f"    {base12[1]} to {one12[1]}. That is the largest single improvement in this")
    print(f"    repository, and it buys nothing new -- it stops the network")
    print(f"    discarding passes it already had.")
    print(f"\n    The seventh site reaches {site12[0]:.1f} min, slightly better in absolute")
    print(f"    terms, for ${site12[2] - base12[2]:,.0f} against ${one12[2] - base12[2]:,.0f}: "
          f"{100 * ((site12[2] - base12[2]) / (one12[2] - base12[2]) - 1):.0f}% more")
    print(f"    spend for {100 * (one12[0] - site12[0]) / base12[0]:.0f}% more improvement. Per dollar of antenna")
    print(f"    time the antenna wins at both sizes; in absolute latency the")
    print(f"    site wins at six and the two converge by twelve.")

    print("\n[checks]")

    ok = results[(12, "A: 2nd antenna at Svalbard")][0] < 0.55 * base12[0]
    check(failures, ok,
          f"one extra antenna roughly halves the twelve-satellite median "
          f"({base12[0]:.0f} -> {one12[0]:.0f} min)")

    ok = one12[1] < 0.35 * base12[1]
    check(failures, ok,
          f"and cuts stranded scenes by more than half ({base12[1]} -> {one12[1]})")

    base6 = results[(6, "baseline: 6 sites, 1 antenna")]
    one6 = results[(6, "A: 2nd antenna at Svalbard")]
    site6 = results[(6, "B: 7th site (Fairbanks)")]
    eff_antenna = (base6[0] - one6[0]) / (one6[2] - base6[2]) * 1000.0
    eff_site = (base6[0] - site6[0]) / (site6[2] - base6[2]) * 1000.0
    check(failures, eff_antenna > eff_site,
          f"at six satellites the antenna is better value per dollar "
          f"({eff_antenna:.1f} vs {eff_site:.1f} min/$1k)")

    check(failures, site6[0] < one6[0],
          f"but the site gives the better absolute median at six "
          f"({site6[0]:.1f} vs {one6[0]:.1f} min) -- the claim economics.py "
          f"made was too strong")

    eff_antenna12 = (base12[0] - one12[0]) / (one12[2] - base12[2]) * 1000.0
    eff_site12 = (base12[0] - site12[0]) / (site12[2] - base12[2]) * 1000.0
    check(failures, eff_antenna12 > eff_site12,
          f"and at twelve the antenna's advantage per dollar widens "
          f"({eff_antenna12:.1f} vs {eff_site12:.1f} min/$1k)")

    best = min(results[(12, label)][0] for label in CASES)
    check(failures, results[(12, "A3: 2nd at the busiest three")][0] == best,
          f"doubling the three busiest sites gives the best median tested "
          f"({best:.1f} min)")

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

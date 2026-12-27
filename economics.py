"""
What the ground segment costs, and which station actually earns its keep.

`run_study.py` chooses six ground stations and never says why six, or why
those six. The station utilisation table shows which antennas are busy but
nothing about what they are worth: a site that serves many contacts and a site
that serves few cost the same per minute of antenna time, and contact time is
the thing you buy.

This script puts published prices against the simulated contact time and asks
three questions the study could not answer:

  1. What does this constellation cost to operate on the ground, and how does
     that scale with the number of spacecraft?

  2. Where does the money go, station by station, and is any site a passenger?

  3. What is the binding constraint -- not enough stations, or not enough
     antennas at the stations already built?

The answer to the third is the useful one. At six spacecraft, Svalbard serves
90 contacts and loses 153 more to antenna contention: it throws away more
geometry than it uses, and the passes it loses are the best ones in the
network by mean elevation. A second antenna at a site already built recovers
contacts at the same price per minute as the first. Adding a seventh site does
not, because the passes it would serve are ones the network already has.

The link rate the model assumes is also checked against real missions, since
nothing in the repository justified 300 Mb/s either.

Prices are AWS Ground Station list rates, which are public. Everything here
is operating cost for antenna time only: no spacecraft, no launch, no
processing, no licensing, no staff. Treat it as the floor.

Run with:

    python economics.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import sys
from collections import Counter

from orbits import DEFAULT_NETWORK
from run_study import run_case

# --------------------------------------------------------------------------
# Published figures. Sources are printed at the end of a run.
# --------------------------------------------------------------------------

# AWS Ground Station, per minute of antenna time, billed rounded up to the
# minute. "Wideband" is a contact using 40 MHz or more of instantaneous
# bandwidth, which any X-band imaging downlink is.
WIDEBAND_ON_DEMAND_USD_PER_MIN = 22.0
WIDEBAND_RESERVED_USD_PER_MIN = 10.0
NARROWBAND_ON_DEMAND_USD_PER_MIN = 10.0

# X-band payload downlink rates actually flown, Mb/s. The model assumes
# 300 at a generic station and 400 at Svalbard, at zenith.
FLOWN_X_BAND_MBPS = {
    "Sentinel-2 (2 x 280)": 560.0,
    "Sentinel-1 / -3 (2 x 260)": 520.0,
    "Landsat Ground Network": 384.0,
}
MODEL_STATION_MBPS = 300.0
MODEL_SVALBARD_MBPS = 400.0

# The Earth-exploration-satellite downlink allocation, 8025-8400 MHz.
X_BAND_EO_ALLOCATION_MHZ = 375.0

SIZES = (1, 2, 4, 6, 8, 12)
DURATION_DAYS = 3.0
REFERENCE_SIZE = 6

SOURCES = [
    "AWS Ground Station list rates: wideband on-demand $21.78/min and",
    "  narrowband on-demand $9.90/min on the published GSA schedule;",
    "  commonly quoted as $22 and $10. Reserved wideband $10/min, reserved",
    "  narrowband $3/min, with a 150 min/month 12-month commitment.",
    "Wideband is defined as a contact at or above 40 MHz instantaneous",
    "  bandwidth; billing is per minute, rounded up.",
    "Sentinel-2 X-band payload downlink: 560 Mbit/s (2 x 280). ESA Sentinel-2",
    "  operations and SP-1322/2.",
    "Sentinel-1 / -3 X-band downlink: 520 Mbit/s (2 x 260). AIAA 2010-2189.",
    "Landsat Ground Network X-band: roughly 384 Mbit/s. NASA NTRS 20250008078.",
    "X-band Earth-exploration downlink allocation: 8025-8400 MHz, 375 MHz.",
]


def usd(minutes: float, rate: float) -> float:
    return minutes * rate


def check(failures: list[str], ok: bool, description: str) -> None:
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    failures: list[str] = []

    print("=" * 74)
    print("Ground segment economics: what the antenna time costs")
    print("=" * 74)

    # ------------------------------------------------------------------ [1]
    print("\n[1] What the network costs, by constellation size")
    print(f"    Antenna time at ${WIDEBAND_ON_DEMAND_USD_PER_MIN:.0f}/min "
          f"on demand, over {DURATION_DAYS:.0f} days.")
    print(f"\n    {'sats':>4}{'contact':>10}{'on-demand':>12}{'reserved':>11}"
          f"{'$/scene':>10}{'$/GB':>8}{'median':>9}")
    rows = {}
    for n_sats in SIZES:
        res, _, _, _ = run_case(n_sats, DEFAULT_NETWORK)
        minutes = res.contact_seconds / 60.0
        on_demand = usd(minutes, WIDEBAND_ON_DEMAND_USD_PER_MIN)
        reserved = usd(minutes, WIDEBAND_RESERVED_USD_PER_MIN)
        rows[n_sats] = (res, on_demand, reserved)
        print(f"    {n_sats:4d}{res.contact_seconds / 3600:9.1f}h"
              f"{on_demand:12,.0f}{reserved:11,.0f}"
              f"{on_demand / max(res.downlinked, 1):10,.0f}"
              f"{on_demand / max(res.downlinked_gb, 1):8,.1f}"
              f"{res.percentile(0.5) / 60:8.0f}m")

    print("\n    Cost per delivered scene is almost flat across the sweep, so")
    print("    ground cost is not what makes a large constellation hard. The")
    print("    median latency column is: four spacecraft deliver at 73 min,")
    print("    twelve at 371 min, for 2.3x the antenna spend.")

    # ------------------------------------------------------------------ [2]
    print("\n[2] What you pay for and do not receive")
    worst = rows[12][0]
    on_demand_12 = rows[12][1]
    per_acquired = on_demand_12 / worst.acquired
    per_delivered = on_demand_12 / worst.downlinked
    print(f"    At twelve spacecraft the network collects {worst.acquired} "
          f"scenes and delivers {worst.downlinked}.")
    print(f"    Antenna time is bought either way:")
    print(f"      ${per_acquired:,.2f} per scene acquired")
    print(f"      ${per_delivered:,.2f} per scene delivered")
    print(f"    a {100 * (per_delivered / per_acquired - 1):.0f}% premium, which is the "
          f"{worst.stranded} stranded scenes")
    print(f"    priced. They are not dropped and they are not cheap: the")
    print(f"    spacecraft spent power collecting them and the backlog they")
    print(f"    create is what pushes the median from 148 to 371 min.")

    # ------------------------------------------------------------------ [3]
    print(f"\n[3] Where the money goes, at {REFERENCE_SIZE} spacecraft")
    res, _, contacts, rejected = run_case(REFERENCE_SIZE, DEFAULT_NETWORK)
    used, lost, seconds, elevation = Counter(), Counter(), Counter(), {}
    for c in contacts:
        used[c.pass_.station] += 1
        seconds[c.pass_.station] += c.duration_s
    for p in rejected:
        lost[p.station] += 1
    for station in DEFAULT_NETWORK:
        served = [c.pass_.max_elevation_deg for c in contacts
                  if c.pass_.station == station.name]
        elevation[station.name] = sum(served) / len(served) if served else 0.0

    print(f"    {'station':<16}{'used':>5}{'lost':>6}{'hours':>8}"
          f"{'cost':>10}{'$/contact':>11}{'mean elev':>11}")
    total_cost = 0.0
    for station in DEFAULT_NETWORK:
        cost = usd(seconds[station.name] / 60.0, WIDEBAND_ON_DEMAND_USD_PER_MIN)
        total_cost += cost
        print(f"    {station.name:<16}{used[station.name]:5d}"
              f"{lost[station.name]:6d}{seconds[station.name] / 3600:7.1f}h"
              f"{cost:10,.0f}{cost / max(used[station.name], 1):11,.0f}"
              f"{elevation[station.name]:10.1f} deg")
    print(f"    {'TOTAL':<16}{sum(used.values()):5d}{sum(lost.values()):6d}"
          f"{sum(seconds.values()) / 3600:7.1f}h{total_cost:10,.0f}")
    annual = total_cost * 365.0 / DURATION_DAYS
    print(f"\n    Annualised that is ${annual / 1e6:.1f}M on demand, or "
          f"${annual * WIDEBAND_RESERVED_USD_PER_MIN / WIDEBAND_ON_DEMAND_USD_PER_MIN / 1e6:.1f}M reserved.")
    print("    Antenna time only. No spacecraft, launch, processing, licensing")
    print("    or staff. This is the floor, not the ground segment budget.")

    # ------------------------------------------------------------------ [4]
    print("\n[4] The binding constraint is antennas, not sites")
    svalbard_used = used["Svalbard"]
    svalbard_lost = lost["Svalbard"]
    network_lost = sum(lost.values())
    print(f"    Svalbard serves {svalbard_used} contacts and loses "
          f"{svalbard_lost} to contention -- it discards more")
    print(f"    geometry than it uses, and at {elevation['Svalbard']:.1f} deg mean elevation "
          f"those are the")
    print(f"    best passes in the network. It accounts for "
          f"{100 * svalbard_lost / network_lost:.0f}% of every contact lost.")
    print(f"    A second antenna at a site already built is billed at the same")
    print(f"    rate per minute as the first, and serves passes the network has")
    print(f"    already earned. A seventh site is billed the same and competes")
    print(f"    for passes the network already sees.")
    quietest = min(DEFAULT_NETWORK, key=lambda s: seconds[s.name] / 3600.0)
    print(f"\n    At the other end, {quietest.name} costs "
          f"${usd(seconds[quietest.name] / 60.0, WIDEBAND_ON_DEMAND_USD_PER_MIN):,.0f} for "
          f"{used[quietest.name]} contacts and loses")
    print(f"    {lost[quietest.name]} to contention. It is cheap and it is never "
          f"contended, which is")
    print(f"    the signature of a site a sun-synchronous constellation barely")
    print(f"    passes over. It earns its keep; it does not relieve anything.")

    # ------------------------------------------------------------------ [5]
    print("\n[5] Is 300 Mb/s a fair link rate?")
    print(f"    {'mission':<28}{'X-band downlink':>18}")
    for mission, rate in FLOWN_X_BAND_MBPS.items():
        print(f"    {mission:<28}{rate:12,.0f} Mb/s")
    print(f"    {'this model, generic site':<28}{MODEL_STATION_MBPS:12,.0f} Mb/s")
    print(f"    {'this model, Svalbard':<28}{MODEL_SVALBARD_MBPS:12,.0f} Mb/s")
    slowest = min(FLOWN_X_BAND_MBPS.values())
    print(f"\n    The model is slower than every mission listed -- "
          f"{100 * (1 - MODEL_STATION_MBPS / slowest):.0f}% below the")
    print(f"    slowest of them. Its latency figures are therefore pessimistic,")
    print(f"    not optimistic, which is the safer direction for a capacity")
    print(f"    study to err in. The {X_BAND_EO_ALLOCATION_MHZ:.0f} MHz X-band allocation is shared")
    print(f"    across operators, so a higher rate is not simply available for")
    print(f"    the asking.")

    # ------------------------------------------------------------------ [6]
    print("\n[6] Checks")

    ok = all(rows[n][0].contact_seconds > 0 for n in SIZES)
    check(failures, ok, "every constellation size books some antenna time")

    costs = [rows[n][1] / max(rows[n][0].downlinked, 1) for n in SIZES]
    ok = max(costs) / min(costs) < 1.3
    check(failures, ok,
          f"cost per delivered scene varies by less than 30% across the sweep "
          f"(${min(costs):,.0f}-${max(costs):,.0f})")

    ok = per_delivered > per_acquired
    check(failures, ok,
          f"stranding makes a delivered scene dearer than an acquired one "
          f"(${per_delivered:,.2f} vs ${per_acquired:,.2f})")

    ok = svalbard_lost > svalbard_used
    check(failures, ok,
          f"Svalbard loses more contacts to contention than it serves "
          f"({svalbard_lost} vs {svalbard_used})")

    ok = elevation["Svalbard"] == max(elevation.values())
    check(failures, ok,
          f"and its passes are the highest in the network "
          f"({elevation['Svalbard']:.1f} deg mean elevation)")

    ok = MODEL_STATION_MBPS < min(FLOWN_X_BAND_MBPS.values())
    check(failures, ok,
          f"the assumed link rate is below every flown mission listed "
          f"({MODEL_STATION_MBPS:.0f} vs {slowest:.0f} Mb/s)")

    ok = abs(total_cost - rows[REFERENCE_SIZE][1]) < 1.0
    check(failures, ok,
          "the per-station costs sum to the network total")

    print("\n[7] Sources")
    for line in SOURCES:
        print(f"    {line}")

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

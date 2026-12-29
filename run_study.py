"""
Constellation sizing study: what actually limits data latency?

Run with:  python run_study.py

Writes four SVG figures into results/ and prints summary tables.

Three things can bound how old your data is when it reaches a customer:

  1. not enough contact time (geometry / station count)
  2. not enough link rate during the contacts you do get
  3. not enough satellites, so the target is not revisited often enough

They fail differently, and the point of this study is that they are
distinguishable from the outputs: a storage-bound system drops acquisitions,
a contact-bound system grows a backlog, and a revisit-bound system has low
latency but simply collects less.
"""

from __future__ import annotations

import os
from collections import Counter

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from sgp4.api import jday

from downlink import LinkModel, build_tasking, schedule_contacts, simulate
from orbits import DEFAULT_NETWORK, build_constellation, find_passes

RESULTS = os.path.join(os.path.dirname(__file__), "results")
os.makedirs(RESULTS, exist_ok=True)

EPOCH_JD = sum(jday(2026, 6, 1, 0, 0, 0))
DURATION_S = 3 * 86400.0
ALTITUDE_KM = 550.0
SCENE_GB = 4.0
SCENES_PER_ORBIT = 6.0
STORAGE_GB = 256.0

POLAR_ONLY = [s for s in DEFAULT_NETWORK if abs(s.lat_deg) > 45.0]


def run_case(n_sats, stations, scenes_per_orbit=SCENES_PER_ORBIT,
             storage_gb=STORAGE_GB, link=None, step_s=20.0, antennas=None,
             sats=None):
    """Run one case end to end.

    Pass `sats` to study a constellation geometry other than the default
    two-satellites-per-plane arrangement; constellation.py does this. Leaving
    it None reproduces every published number in this repository.
    """
    link = link or LinkModel(reference_range_km=ALTITUDE_KM)
    if sats is None:
        sats = build_constellation(
            n_planes=max(1, n_sats // 2), sats_per_plane=2 if n_sats > 1 else 1,
            altitude_km=ALTITUDE_KM, epoch_jd=EPOCH_JD,
        )[:n_sats]
    passes = find_passes(sats, stations, EPOCH_JD, DURATION_S, step_s=step_s)
    contacts, rejected = schedule_contacts(passes, antennas=antennas)
    acqs = build_tasking(len(sats), DURATION_S, scenes_per_orbit, SCENE_GB)
    res = simulate(acqs, contacts, {s.name: s for s in stations},
                   link, storage_gb, rejected)
    return res, passes, contacts, rejected


# --------------------------------------------------------------------------

def figure_latency_vs_satellites():
    counts = [1, 2, 4, 6, 8, 12]
    rows = []
    for n in counts:
        res, passes, contacts, rejected = run_case(n, DEFAULT_NETWORK)
        rows.append((n, res, len(passes), len(contacts), len(rejected)))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.3))

    med = [r[1].percentile(0.50) / 60 for r in rows]
    p95 = [r[1].percentile(0.95) / 60 for r in rows]
    ax1.plot(counts, med, "o-", color="#1f3b5c", lw=1.9, ms=5, label="median")
    ax1.plot(counts, p95, "o--", color="#c1542d", lw=1.7, ms=5,
             label="95th percentile")
    ax1.set_xlabel("satellites")
    ax1.set_ylabel("data latency [min]")
    ax1.set_title("Age of data at downlink", loc="left", fontsize=11)
    ax1.grid(alpha=0.25)
    ax1.legend(frameon=False, fontsize=9)

    drops = [100.0 * r[1].dropped / max(r[1].acquired, 1) for r in rows]
    rejects = [100.0 * r[4] / max(r[2], 1) for r in rows]
    ax2.plot(counts, drops, "o-", color="#b3202a", lw=1.9, ms=5,
             label="acquisitions dropped (storage full)")
    ax2.plot(counts, rejects, "o-", color="#2f7a52", lw=1.9, ms=5,
             label="passes lost to antenna conflict")
    ax2.set_xlabel("satellites")
    ax2.set_ylabel("percent")
    ax2.set_title("Where the system starts to break", loc="left", fontsize=11)
    ax2.grid(alpha=0.25)
    ax2.legend(frameon=False, fontsize=9)

    fig.tight_layout()
    path = os.path.join(RESULTS, "latency_vs_satellites.svg")
    fig.savefig(path)
    plt.close(fig)
    return counts, rows, path


def figure_network_comparison():
    networks = {
        "polar stations only": POLAR_ONLY,
        "polar + mid-latitude": DEFAULT_NETWORK,
    }
    out = {}
    for label, net in networks.items():
        res, passes, contacts, rejected = run_case(6, net)
        out[label] = (res, passes, contacts, rejected)

    fig, ax = plt.subplots(figsize=(7.4, 4.3))
    colors = ["#1f3b5c", "#c1542d"]
    for (label, (res, *_)), color in zip(out.items(), colors):
        lat = sorted(l / 60 for l in res.latencies_s)
        if not lat:
            continue
        y = [100.0 * i / (len(lat) - 1) for i in range(len(lat))]
        ax.plot(lat, y, lw=2.0, color=color, label=label)
    ax.set_xlabel("data latency [min]")
    ax.set_ylabel("percent of scenes downlinked by this age")
    ax.set_title("Adding mid-latitude stations to a polar network",
                 loc="left", fontsize=11)
    ax.grid(alpha=0.25)
    ax.legend(frameon=False, fontsize=9)
    fig.tight_layout()
    path = os.path.join(RESULTS, "network_comparison.svg")
    fig.savefig(path)
    plt.close(fig)
    return out, path


def figure_tasking_load():
    loads = [2, 4, 6, 8, 10, 14]
    med, p95, drop = [], [], []
    for load in loads:
        res, *_ = run_case(6, DEFAULT_NETWORK, scenes_per_orbit=load)
        med.append(res.percentile(0.50) / 60)
        p95.append(res.percentile(0.95) / 60)
        drop.append(100.0 * res.dropped / max(res.acquired, 1))

    fig, ax = plt.subplots(figsize=(7.4, 4.3))
    ax.plot(loads, med, "o-", color="#1f3b5c", lw=1.9, ms=5, label="median latency")
    ax.plot(loads, p95, "o--", color="#c1542d", lw=1.7, ms=5, label="95th percentile")
    ax.set_xlabel("scenes acquired per orbit per satellite")
    ax.set_ylabel("data latency [min]")
    ax.grid(alpha=0.25)
    ax.legend(frameon=False, fontsize=9, loc="upper left")

    ax2 = ax.twinx()
    ax2.plot(loads, drop, "s:", color="#b3202a", lw=1.5, ms=4,
             label="dropped")
    ax2.set_ylabel("acquisitions dropped [%]", color="#b3202a")
    ax2.tick_params(axis="y", colors="#b3202a")

    ax.set_title("Latency collapses once the downlink saturates",
                 loc="left", fontsize=11)
    fig.tight_layout()
    path = os.path.join(RESULTS, "tasking_load.svg")
    fig.savefig(path)
    plt.close(fig)
    return loads, med, p95, drop, path


def figure_station_utilisation():
    res, passes, contacts, rejected = run_case(6, DEFAULT_NETWORK)
    used = Counter(c.pass_.station for c in contacts)
    lost = Counter(p.station for p in rejected)
    names = [s.name for s in DEFAULT_NETWORK]

    fig, ax = plt.subplots(figsize=(7.8, 4.3))
    x = range(len(names))
    ax.bar([i - 0.2 for i in x], [used.get(n, 0) for n in names],
           width=0.4, color="#1f3b5c", label="contacts used")
    ax.bar([i + 0.2 for i in x], [lost.get(n, 0) for n in names],
           width=0.4, color="#c1542d", label="passes lost to conflict")
    ax.set_xticks(list(x))
    ax.set_xticklabels(names, rotation=20, ha="right")
    ax.set_ylabel("passes over 3 days")
    ax.set_title("Six satellites, six stations: where contention lands",
                 loc="left", fontsize=11)
    ax.grid(alpha=0.25, axis="y")
    ax.legend(frameon=False, fontsize=9)
    fig.tight_layout()
    path = os.path.join(RESULTS, "station_utilisation.svg")
    fig.savefig(path)
    plt.close(fig)
    return used, lost, path


# --------------------------------------------------------------------------

def main():
    print("=" * 70)
    print(f"LEO imaging constellation: downlink capacity and data latency")
    print(f"{ALTITUDE_KM:.0f} km sun-synchronous, {DURATION_S/86400:.0f}-day "
          f"simulation, {SCENE_GB:.0f} GB scenes")
    print("=" * 70)

    counts, rows, p1 = figure_latency_vs_satellites()
    print("\n[1] Latency vs constellation size (full 6-station network)")
    # Report stranded alongside dropped. Reporting drops on their own makes
    # this table read 0.0% at every size, which looks like a system losing
    # nothing -- while at twelve spacecraft 517 of 3,252 scenes are still
    # sitting onboard when the run ends and never reach the ground at all.
    print(f"    {'sats':>5} {'median':>9} {'p95':>9} {'dropped':>9} "
          f"{'stranded':>10} {'passes':>8} {'used':>6} {'lost':>6}")
    for n, res, npass, ncon, nrej in rows:
        print(f"    {n:5d} {res.percentile(0.5)/60:8.1f}m "
              f"{res.percentile(0.95)/60:8.1f}m "
              f"{100*res.dropped/max(res.acquired,1):8.1f}% "
              f"{100*res.stranded/max(res.acquired,1):9.1f}% "
              f"{npass:8d} {ncon:6d} {nrej:6d}")
    print(f"    -> {p1}")

    nets, p2 = figure_network_comparison()
    print("\n[2] Ground network comparison (6 satellites)")
    for label, (res, passes, contacts, rejected) in nets.items():
        print(f"    {label:24s} median {res.percentile(0.5)/60:6.1f} min, "
              f"p95 {res.percentile(0.95)/60:6.1f} min, "
              f"{res.downlinked_gb:7.0f} GB down, "
              f"{res.contact_seconds/3600:5.1f} contact-hours")
    print(f"    -> {p2}")

    loads, med, p95, drop, p3 = figure_tasking_load()
    print("\n[3] Tasking load sweep (6 satellites)")
    print(f"    {'scenes/orbit':>13} {'median':>9} {'p95':>9} {'dropped':>9}")
    for l, m, p, d in zip(loads, med, p95, drop):
        print(f"    {l:13d} {m:8.1f}m {p:8.1f}m {d:8.1f}%")
    print(f"    -> {p3}")

    used, lost, p4 = figure_station_utilisation()
    print("\n[4] Station utilisation (6 satellites, 3 days)")
    for s in DEFAULT_NETWORK:
        print(f"    {s.name:14s} used {used.get(s.name,0):4d}   "
              f"lost to conflict {lost.get(s.name,0):4d}")
    print(f"    -> {p4}")
    print()


if __name__ == "__main__":
    main()

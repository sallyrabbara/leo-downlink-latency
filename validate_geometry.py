"""Check the pass geometry against an independent implementation.

Everything in this repository sits on top of one homemade calculation: given a
spacecraft state from SGP4, where is it in the sky as seen from a ground
station, and when does it rise and set. Propagation itself is not homemade --
it is the reference `sgp4` library -- but `gmst_rad`, `teme_to_ecef`, the
topocentric rotation and the bisection that refines horizon crossings all are.
Every latency number in the paper is downstream of them and none of them had
ever been checked against anything.

Two independent checks are applied.

Skyfield covers the frame and look-angle work. It uses the same SGP4
propagator, so it does not re-validate propagation, but its TEME-to-ITRF rotation, its geodetic
station model and its altazimuth transformation are separate implementations
by a separate author, and they include refinements this repository omits
(polar motion, a fuller nutation series). Agreement therefore bounds the error
in the homemade geometry; disagreement would localise it.

pyorbital covers the propagator. It implements SGP4/SDP4 itself in Python
rather than wrapping the reference C library, so comparing against it closes
the one hole Skyfield leaves. The elements are passed across as a TLE, whose
round-trip through the published seven-digit fields is itself checked.

Run with:

    python validate_geometry.py

Exits non-zero if any check fails.
"""

from __future__ import annotations

import math
import sys

import numpy as np
from skyfield.api import EarthSatellite, load, wgs84

from orbits import build_satellite, find_passes
from run_study import DEFAULT_NETWORK, DURATION_S, EPOCH_JD

ALTITUDE_KM = 550.0
SAMPLE_S = 30.0
ELEV_TOL_DEG = 0.05      # agreement required on instantaneous elevation
EDGE_TOL_S = 5.0         # agreement required on rise and set times
POS_TOL_M = 50.0         # agreement required against an independent SGP4


def tle_for(altitude_km, raan_deg, ma_deg, epoch_jd, satnum=1,
            ecc=1e-4, bstar=1e-5):
    """The same elements build_satellite uses, written as a TLE."""
    import datetime
    from orbits import MU, R_EARTH, sun_synchronous_inclination
    inc = sun_synchronous_inclination(altitude_km, ecc)
    a = R_EARTH + altitude_km
    n_rev_day = math.sqrt(MU / a ** 3) * 86400.0 / (2 * math.pi)
    dt = (datetime.datetime(1858, 11, 17)
          + datetime.timedelta(days=epoch_jd - 2400000.5))
    doy = (dt - datetime.datetime(dt.year, 1, 1)).total_seconds() / 86400.0 + 1
    e = int(math.floor(math.log10(abs(bstar)))) + 1
    bs = f"{' ' if bstar > 0 else '-'}{int(round(abs(bstar)/10**e*1e5)):05d}{e:+d}"
    l1 = (f"1 {satnum:05d}U 24001A   {dt.year % 100:02d}{doy:012.8f}"
          f"  .00000000  00000-0 {bs} 0  999")
    l2 = (f"2 {satnum:05d} {inc:8.4f} {raan_deg:8.4f} "
          f"{int(round(ecc*1e7)):07d} {0.0:8.4f} {ma_deg:8.4f} "
          f"{n_rev_day:11.8f}    1")
    ck = lambda l: l[:68] + str(sum(int(c) if c.isdigit() else (1 if c == '-'
                                    else 0) for c in l[:68]) % 10)
    return ck(l1), ck(l2)


def check(failures, ok, description):
    print(f"    [{'ok  ' if ok else 'FAIL'}] {description}")
    if not ok:
        failures.append(description)


def main() -> int:
    failures: list[str] = []
    ts = load.timescale(builtin=True)

    print("=" * 74)
    print("Independent check of the pass geometry, against Skyfield")
    print("=" * 74)

    sats = [build_satellite(ALTITUDE_KM, raan, ma, EPOCH_JD, satnum=i + 1)
            for i, (raan, ma) in enumerate(
                [(0.0, 0.0), (60.0, 120.0), (180.0, 240.0)])]
    station = next(s for s in DEFAULT_NETWORK if s.name == "Svalbard")
    sf_site = wgs84.latlon(station.lat_deg, station.lon_deg,
                           elevation_m=station.alt_km * 1000.0)

    print(f"\n[1] Instantaneous elevation at {station.name}, "
          f"{len(sats)} spacecraft, {SAMPLE_S:.0f} s sampling over "
          f"{DURATION_S/86400:.0f} days")

    worst = 0.0
    worst_above = 0.0
    n = 0
    for sat in sats:
        sf_sat = EarthSatellite.from_satrec(sat, ts)
        t_rel = np.arange(0.0, DURATION_S, SAMPLE_S)
        jd = EPOCH_JD + t_rel / 86400.0
        sf_t = ts.ut1_jd(jd)
        alt, _az, _d = (sf_sat - sf_site).at(sf_t).altaz()
        sf_elev = alt.degrees

        ours = np.array([_our_elevation(sat, station, t) for t in t_rel])
        d = np.abs(ours - sf_elev)
        n += d.size
        worst = max(worst, float(d.max()))
        above = sf_elev > station.elevation_mask_deg
        if above.any():
            worst_above = max(worst_above, float(d[above].max()))

    print(f"    samples compared          {n}")
    print(f"    worst disagreement        {worst:.4f} deg")
    print(f"    worst while above the mask {worst_above:.4f} deg")

    print("\n[2] Rise and set times")
    ours = find_passes(sats, [station], EPOCH_JD, DURATION_S, step_s=SAMPLE_S)
    ours = sorted(ours, key=lambda p: p.start_s)
    sf_passes = []
    for sat in sats:
        sf_sat = EarthSatellite.from_satrec(sat, ts)
        t0 = ts.ut1_jd(EPOCH_JD)
        t1 = ts.ut1_jd(EPOCH_JD + DURATION_S / 86400.0)
        times, events = sf_sat.find_events(
            sf_site, t0, t1, altitude_degrees=station.elevation_mask_deg)
        start = None
        for t, e in zip(times, events):
            rel = (t.ut1 - EPOCH_JD) * 86400.0
            if e == 0:
                start = rel
            elif e == 2 and start is not None:
                sf_passes.append((start, rel))
                start = None
    sf_passes.sort()

    print(f"    passes found, ours        {len(ours)}")
    print(f"    passes found, Skyfield    {len(sf_passes)}")

    matched, d_start, d_end = 0, [], []
    for a, b in sf_passes:
        near = [p for p in ours if abs(p.start_s - a) < 120.0]
        if near:
            p = min(near, key=lambda p: abs(p.start_s - a))
            matched += 1
            d_start.append(abs(p.start_s - a))
            d_end.append(abs(p.end_s - b))
    if d_start:
        print(f"    matched                   {matched}")
        print(f"    worst rise disagreement   {max(d_start):.2f} s")
        print(f"    worst set disagreement    {max(d_end):.2f} s")
        print(f"    median rise disagreement  "
              f"{float(np.median(d_start)):.2f} s")

    print("\n[3] Propagation, against an independent SGP4 (pyorbital)")
    import datetime
    from pyorbital.orbital import Orbital
    from sgp4.api import Satrec as _SR
    l1, l2 = tle_for(ALTITUDE_KM, 0.0, 0.0, EPOCH_JD)
    base = (datetime.datetime(1858, 11, 17)
            + datetime.timedelta(days=EPOCH_JD - 2400000.5))
    t = np.arange(0.0, DURATION_S, 300.0)
    jds = np.full(t.shape, EPOCH_JD)

    # the TLE must first reproduce the element set sgp4init was given
    _e, r_tle, _v = _SR.twoline2rv(l1, l2).sgp4_array(jds, t / 86400.0)
    _e, r_ours, _v = sats[0].sgp4_array(jds, t / 86400.0)
    roundtrip = np.linalg.norm(np.array(r_tle) - np.array(r_ours),
                               axis=1).max() * 1000.0

    orb = Orbital("TEST", line1=l1, line2=l2)
    r_py = np.array([orb.get_position(base + datetime.timedelta(seconds=float(x)),
                                      normalize=False)[0] for x in t])
    d_pos = np.linalg.norm(np.array(r_tle) - r_py, axis=1) * 1000.0
    print(f"    TLE round-trip error      {roundtrip:7.1f} m")
    print(f"    samples compared          {len(t)}")
    print(f"    worst position difference {d_pos.max()*1000:9.3f} mm")
    print(f"    mean position difference  {d_pos.mean()*1000:9.3f} mm")
    print(f"    (SGP4 is closed-form and deterministic, so two faithful")
    print(f"     implementations should agree to double-precision round-off)")

    print("\n[4] Checks")
    check(failures, worst_above < ELEV_TOL_DEG,
          f"elevation agrees to {ELEV_TOL_DEG} deg while a spacecraft is up "
          f"(worst {worst_above:.4f})")
    check(failures, len(ours) == len(sf_passes),
          f"both implementations find the same number of passes "
          f"({len(ours)} vs {len(sf_passes)})")
    check(failures, matched == len(sf_passes),
          f"every Skyfield pass has one of ours within two minutes")
    if d_start:
        check(failures, max(d_start) < EDGE_TOL_S,
              f"rise times agree to {EDGE_TOL_S:.0f} s "
              f"(worst {max(d_start):.2f})")
        check(failures, max(d_end) < EDGE_TOL_S,
              f"set times agree to {EDGE_TOL_S:.0f} s "
              f"(worst {max(d_end):.2f})")

    check(failures, roundtrip < POS_TOL_M,
          f"the TLE reproduces the element set ({roundtrip:.1f} m)")
    check(failures, d_pos.max() < POS_TOL_M,
          f"an independent SGP4 implementation agrees to {POS_TOL_M:.0f} m "
          f"over three days (worst {d_pos.max():.1f})")

    print("\n" + "=" * 74)
    if failures:
        print(f"FAILED: {len(failures)} check(s)")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("All checks passed.")
    return 0


def _our_elevation(sat, station, t_s):
    """The repository's own topocentric elevation, called directly.

    propagate() already returns ECEF; rotating it again is a bug I made once
    and it is worth the comment.
    """
    from orbits import propagate
    ecef = propagate(sat, EPOCH_JD, np.array([t_s]))[0]
    return station.look_angles(ecef)[0]


if __name__ == "__main__":
    sys.exit(main())

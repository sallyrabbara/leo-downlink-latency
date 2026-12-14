"""
Orbit construction and ground-station geometry for a LEO imaging mission.

Propagation is real SGP4 (via the `sgp4` package), not a circular-orbit
approximation. Satellites are built from classical elements rather than
shipped as a TLE file, for one reason: a TLE committed to a repository is
wrong within a week, and a study that silently depends on stale elements is
worse than one that states its orbit outright. `load_tle_file` is provided so
the same pipeline runs against real elements when you have fresh ones.

Frames: SGP4 returns TEME. Converting TEME to ECEF here is a rotation about
the z-axis by Greenwich Mean Sidereal Time, which ignores polar motion and
the equation of the equinoxes. That is good to a few hundred metres of
ground position, which is irrelevant for access windows measured in minutes
but would matter for anything pointing-related.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from sgp4.api import WGS72, Satrec, jday

# WGS-84 ellipsoid
R_EARTH = 6378.137           # km, equatorial radius
F_EARTH = 1.0 / 298.257223563
E2_EARTH = F_EARTH * (2.0 - F_EARTH)

MU = 398600.4418             # km^3/s^2
J2 = 1.08262668e-3
SUN_SYNC_NODE_RATE = 1.99106e-7   # rad/s, 360 deg per tropical year


# --------------------------------------------------------------------------
# Time
# --------------------------------------------------------------------------

def gmst_rad(jd_ut1: float, fr: float = 0.0) -> float:
    """Greenwich Mean Sidereal Time in radians (IAU 1982 polynomial)."""
    tut1 = ((jd_ut1 - 2451545.0) + fr) / 36525.0
    seconds = (67310.54841
               + (876600.0 * 3600.0 + 8640184.812866) * tut1
               + 0.093104 * tut1**2
               - 6.2e-6 * tut1**3)
    return math.radians((seconds % 86400.0) / 240.0) % (2.0 * math.pi)


def teme_to_ecef(r_teme: np.ndarray, jd: float, fr: float) -> np.ndarray:
    """Rotate a TEME position vector into ECEF."""
    theta = gmst_rad(jd, fr)
    c, s = math.cos(theta), math.sin(theta)
    return np.array([
        c * r_teme[0] + s * r_teme[1],
        -s * r_teme[0] + c * r_teme[1],
        r_teme[2],
    ])


# --------------------------------------------------------------------------
# Ground stations
# --------------------------------------------------------------------------

@dataclass
class GroundStation:
    name: str
    lat_deg: float
    lon_deg: float
    alt_km: float = 0.0
    elevation_mask_deg: float = 5.0
    downlink_rate_mbps: float = 300.0

    @property
    def ecef(self) -> np.ndarray:
        """Station position in ECEF, on the WGS-84 ellipsoid."""
        lat = math.radians(self.lat_deg)
        lon = math.radians(self.lon_deg)
        n = R_EARTH / math.sqrt(1.0 - E2_EARTH * math.sin(lat) ** 2)
        x = (n + self.alt_km) * math.cos(lat) * math.cos(lon)
        y = (n + self.alt_km) * math.cos(lat) * math.sin(lon)
        z = (n * (1.0 - E2_EARTH) + self.alt_km) * math.sin(lat)
        return np.array([x, y, z])

    def look_angles(self, sat_ecef: np.ndarray) -> tuple[float, float, float]:
        """Elevation (deg), azimuth (deg) and slant range (km)."""
        lat = math.radians(self.lat_deg)
        lon = math.radians(self.lon_deg)
        delta = sat_ecef - self.ecef

        sin_lat, cos_lat = math.sin(lat), math.cos(lat)
        sin_lon, cos_lon = math.sin(lon), math.cos(lon)

        # ECEF -> SEZ (south, east, zenith)
        south = (sin_lat * cos_lon * delta[0]
                 + sin_lat * sin_lon * delta[1]
                 - cos_lat * delta[2])
        east = -sin_lon * delta[0] + cos_lon * delta[1]
        zenith = (cos_lat * cos_lon * delta[0]
                  + cos_lat * sin_lon * delta[1]
                  + sin_lat * delta[2])

        rng = float(np.linalg.norm(delta))
        elevation = math.degrees(math.asin(max(-1.0, min(1.0, zenith / rng))))
        azimuth = math.degrees(math.atan2(east, -south)) % 360.0
        return elevation, azimuth, rng


# A polar-heavy network, which is what a sun-synchronous imaging mission
# actually uses: high-latitude stations see a near-polar orbit on almost
# every revolution, mid-latitude ones see it a few times a day.
DEFAULT_NETWORK = [
    GroundStation("Svalbard",      78.23,   15.39, 0.46, 5.0, 400.0),
    GroundStation("Tromso",        69.66,   18.94, 0.10, 5.0, 300.0),
    GroundStation("Inuvik",        68.32, -133.54, 0.10, 5.0, 300.0),
    GroundStation("Punta Arenas", -52.94,  -70.85, 0.03, 5.0, 300.0),
    GroundStation("Awarua",       -46.53,  168.38, 0.01, 5.0, 300.0),
    GroundStation("Dubai",         25.20,   55.27, 0.01, 10.0, 300.0),
]


# --------------------------------------------------------------------------
# Satellites
# --------------------------------------------------------------------------

def sun_synchronous_inclination(altitude_km: float, ecc: float = 0.0) -> float:
    """Inclination in degrees that gives a sun-synchronous nodal drift.

    From the secular J2 node rate:
        Omega_dot = -3/2 * J2 * (Re/p)^2 * n * cos(i)
    solved for i with Omega_dot set to one revolution per tropical year.
    """
    a = R_EARTH + altitude_km
    p = a * (1.0 - ecc**2)
    n = math.sqrt(MU / a**3)                     # rad/s
    cos_i = -(2.0 * SUN_SYNC_NODE_RATE * p**2) / (3.0 * J2 * R_EARTH**2 * n)
    if not -1.0 <= cos_i <= 1.0:
        raise ValueError(f"no sun-synchronous orbit at {altitude_km} km")
    return math.degrees(math.acos(cos_i))


def build_satellite(
    altitude_km: float,
    raan_deg: float,
    mean_anomaly_deg: float,
    epoch_jd: float,
    inclination_deg: float | None = None,
    ecc: float = 0.0001,
    argp_deg: float = 0.0,
    satnum: int = 1,
    bstar: float = 1.0e-5,
) -> Satrec:
    """Build an SGP4 satellite record from classical elements."""
    if inclination_deg is None:
        inclination_deg = sun_synchronous_inclination(altitude_km, ecc)

    a = R_EARTH + altitude_km
    n_rad_per_min = math.sqrt(MU / a**3) * 60.0

    sat = Satrec()
    sat.sgp4init(
        WGS72,
        "i",                              # improved mode
        satnum,
        epoch_jd - 2433281.5,             # days since 1949-12-31 00:00 UT
        bstar,
        0.0,                              # ndot, unused in SGP4 proper
        0.0,                              # nddot
        ecc,
        math.radians(argp_deg),
        math.radians(inclination_deg),
        math.radians(mean_anomaly_deg),
        n_rad_per_min,
        math.radians(raan_deg),
    )
    return sat


def build_constellation(
    n_planes: int,
    sats_per_plane: int,
    altitude_km: float,
    epoch_jd: float,
) -> list[Satrec]:
    """Evenly spread planes in RAAN, evenly spread satellites in anomaly."""
    sats = []
    k = 1
    for plane in range(n_planes):
        raan = 360.0 * plane / n_planes
        for slot in range(sats_per_plane):
            ma = 360.0 * slot / sats_per_plane
            sats.append(build_satellite(altitude_km, raan, ma, epoch_jd,
                                        satnum=k))
            k += 1
    return sats


def load_tle_file(path: str) -> list[Satrec]:
    """Load real elements, for when you have a fresh TLE set."""
    sats = []
    with open(path) as fh:
        lines = [ln.rstrip() for ln in fh if ln.strip()]
    i = 0
    while i < len(lines):
        if lines[i].startswith("1 ") and i + 1 < len(lines):
            sats.append(Satrec.twoline2rv(lines[i], lines[i + 1]))
            i += 2
        else:
            i += 1
    return sats


# --------------------------------------------------------------------------
# Access windows
# --------------------------------------------------------------------------

@dataclass
class Pass:
    satellite: int
    station: str
    start_s: float          # seconds from epoch
    end_s: float
    max_elevation_deg: float
    min_range_km: float     # slant range at closest approach

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


def propagate(sat: Satrec, epoch_jd: float, times_s: np.ndarray) -> np.ndarray:
    """ECEF positions (km) at the given offsets from epoch. Shape (N, 3)."""
    jds = np.full(times_s.shape, epoch_jd)
    frs = times_s / 86400.0
    errors, r, _ = sat.sgp4_array(jds, frs)
    if np.any(errors != 0):
        bad = int(np.count_nonzero(errors))
        raise RuntimeError(f"SGP4 failed at {bad} of {len(errors)} steps")

    out = np.empty_like(r)
    for i in range(r.shape[0]):
        out[i] = teme_to_ecef(r[i], jds[i], frs[i])
    return out


def find_passes(
    sats: list[Satrec],
    stations: list[GroundStation],
    epoch_jd: float,
    duration_s: float,
    step_s: float = 10.0,
) -> list[Pass]:
    """Find every station access window by coarse stepping plus refinement.

    A 10 s step cannot miss a LEO pass (the shortest useful one is minutes
    long), but it does put the start and end edges up to 10 s out. Edges are
    refined by bisection afterwards, which matters because contact time is
    multiplied by a data rate later and a systematic truncation of every
    window would bias the whole capacity result.
    """
    times = np.arange(0.0, duration_s, step_s)
    passes: list[Pass] = []

    for idx, sat in enumerate(sats):
        ecef = propagate(sat, epoch_jd, times)
        for st in stations:
            look = np.array([st.look_angles(p) for p in ecef])
            elevations = look[:, 0]
            ranges = look[:, 2]
            visible = elevations >= st.elevation_mask_deg
            if not visible.any():
                continue

            edges = np.diff(visible.astype(int))
            starts = list(np.where(edges == 1)[0] + 1)
            ends = list(np.where(edges == -1)[0] + 1)
            if visible[0]:
                starts.insert(0, 0)
            if visible[-1]:
                ends.append(len(times) - 1)

            for s_i, e_i in zip(starts, ends):
                t0 = _refine_edge(sat, st, epoch_jd, times, s_i - 1, s_i, step_s)
                t1 = _refine_edge(sat, st, epoch_jd, times, e_i, e_i - 1, step_s)
                peak = float(elevations[s_i:e_i + 1].max())
                closest = float(ranges[s_i:e_i + 1].min())
                if t1 > t0:
                    passes.append(Pass(idx, st.name, t0, t1, peak, closest))

    passes.sort(key=lambda p: p.start_s)
    return passes


def _refine_edge(sat, station, epoch_jd, times, i_out, i_in, step_s,
                 iterations: int = 12) -> float:
    """Bisect between a non-visible and a visible sample for the crossing."""
    if i_out < 0 or i_out >= len(times):
        return float(times[max(0, min(i_in, len(times) - 1))])
    lo, hi = float(times[i_out]), float(times[i_in])
    for _ in range(iterations):
        mid = 0.5 * (lo + hi)
        pos = propagate(sat, epoch_jd, np.array([mid]))[0]
        if station.look_angles(pos)[0] >= station.elevation_mask_deg:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)

"""
Downlink capacity, station contention and data latency for a LEO imaging
constellation.

The question this answers is not "how many passes do we get" -- that is just
geometry, and `orbits.py` already gives it. It is:

    given a tasking load, how old is the data by the time it reaches the
    ground, and what actually limits that -- contact time, link rate,
    onboard storage, or two satellites wanting the same antenna?

Latency, not raw capacity, is the number an imaging customer feels.
"""

from __future__ import annotations

import math
from copy import copy
from dataclasses import dataclass, field

from orbits import GroundStation, Pass

GB_TO_BITS = 8.0e9


# --------------------------------------------------------------------------
# Link model
# --------------------------------------------------------------------------

@dataclass
class LinkModel:
    """Elevation-dependent achievable rate.

    Received power falls as 1/range², so SNR does too. Throughput follows
    Shannon rather than SNR directly, which is why a pass at 10 degrees is
    not nearly as bad as the raw path loss suggests -- roughly half the
    zenith rate rather than a twentieth. Modelling this as a hard on/off
    mask above a threshold elevation (still common in quick studies) throws
    away a large part of real downlink capacity.
    """

    zenith_snr_db: float = 20.0
    reference_range_km: float = 550.0
    min_rate_fraction: float = 0.15

    def rate_fraction(self, slant_range_km: float) -> float:
        snr_ref = 10.0 ** (self.zenith_snr_db / 10.0)
        snr = snr_ref * (self.reference_range_km / slant_range_km) ** 2
        frac = math.log2(1.0 + snr) / math.log2(1.0 + snr_ref)
        return max(self.min_rate_fraction, min(1.0, frac))


# --------------------------------------------------------------------------
# Tasking
# --------------------------------------------------------------------------

@dataclass
class Acquisition:
    satellite: int
    time_s: float
    size_gb: float
    bits_remaining: float = 0.0
    downlinked_at: float | None = None

    def __post_init__(self):
        if self.bits_remaining == 0.0:
            self.bits_remaining = self.size_gb * GB_TO_BITS

    @property
    def latency_s(self) -> float | None:
        if self.downlinked_at is None:
            return None
        return self.downlinked_at - self.time_s


def build_tasking(
    n_satellites: int,
    duration_s: float,
    scenes_per_orbit: float,
    scene_size_gb: float,
    orbit_period_s: float = 5740.0,
) -> list[Acquisition]:
    """Evenly spaced acquisitions, as a nominal tasking plan would look.

    A real plan is bursty -- it clusters over land and over whatever the
    customer cares about this week. Even spacing is the optimistic case, and
    is called out as such in the README, because burstiness makes latency
    worse rather than better.
    """
    acqs = []
    interval = orbit_period_s / scenes_per_orbit
    for sat in range(n_satellites):
        # Offset each satellite so they do not all image simultaneously.
        t = interval * (sat / max(n_satellites, 1))
        while t < duration_s:
            acqs.append(Acquisition(sat, t, scene_size_gb))
            t += interval
    acqs.sort(key=lambda a: a.time_s)
    return acqs


# --------------------------------------------------------------------------
# Contact scheduling
# --------------------------------------------------------------------------

@dataclass
class Contact:
    pass_: Pass
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)


def schedule_contacts(
    passes: list[Pass],
    setup_s: float = 60.0,
    teardown_s: float = 30.0,
) -> tuple[list[Contact], list[Pass]]:
    """Greedy first-come-first-served scheduling with conflict rejection.

    Two constraints, both real: a satellite has one downlink antenna, and a
    ground station antenna serves one satellite at a time. Setup and teardown
    bracket each contact, representing acquisition of signal and the slew to
    the next target.

    Greedy FCFS is deliberately simple and is not optimal -- a scheduler that
    looked ahead and preferred high-elevation passes would do better. The gap
    between this and optimal is itself a result worth knowing, so the
    rejected list is returned rather than discarded.
    """
    sat_busy_until: dict[int, float] = {}
    station_busy_until: dict[str, float] = {}
    accepted: list[Contact] = []
    rejected: list[Pass] = []

    for p in sorted(passes, key=lambda x: x.start_s):
        usable_start = p.start_s + setup_s
        usable_end = p.end_s - teardown_s
        if usable_end <= usable_start:
            rejected.append(p)
            continue

        if (usable_start < sat_busy_until.get(p.satellite, -1e18)
                or usable_start < station_busy_until.get(p.station, -1e18)):
            rejected.append(p)
            continue

        accepted.append(Contact(p, usable_start, usable_end))
        sat_busy_until[p.satellite] = p.end_s
        station_busy_until[p.station] = p.end_s

    return accepted, rejected


# --------------------------------------------------------------------------
# Simulation
# --------------------------------------------------------------------------

@dataclass
class SimResult:
    latencies_s: list[float] = field(default_factory=list)
    dropped: int = 0
    acquired: int = 0
    downlinked: int = 0
    peak_storage_gb: float = 0.0
    storage_trace: list[tuple[float, int, float]] = field(default_factory=list)
    contact_seconds: float = 0.0
    rejected_passes: int = 0
    downlinked_gb: float = 0.0
    stranded: int = 0
    stranded_gb: float = 0.0

    def storage_trace_for(self, satellite: int) -> list[tuple[float, float]]:
        """Onboard occupancy history of one spacecraft, as (time_s, stored_gb).

        The raw trace interleaves every satellite into a single time-ordered
        list, so for anything but a one-satellite run the combined sequence
        looks like a meaningless sawtooth. Filter it per spacecraft before
        plotting or integrating it.
        """
        return [(t, gb) for t, sat, gb in self.storage_trace if sat == satellite]

    def percentile(self, q: float) -> float:
        if not self.latencies_s:
            return float("nan")
        s = sorted(self.latencies_s)
        k = (len(s) - 1) * q
        lo, hi = math.floor(k), math.ceil(k)
        if lo == hi:
            return s[int(k)]
        return s[lo] * (hi - k) + s[hi] * (k - lo)


def simulate(
    acquisitions: list[Acquisition],
    contacts: list[Contact],
    stations: dict[str, GroundStation],
    link: LinkModel,
    storage_gb: float,
    rejected: list[Pass] | None = None,
) -> SimResult:
    """Event-driven walk through acquisitions and contacts in time order.

    Each satellite holds a FIFO queue. Oldest data goes down first, which is
    the right policy when latency is the metric. When storage fills, new
    acquisitions are dropped rather than overwriting old ones -- the
    conservative choice, and it makes storage pressure visible in the drop
    count instead of hiding it in the latency tail. Each queue owns its
    transfer state, so callers can replay the same acquisition plan.
    """
    res = SimResult()
    queues: dict[int, list[Acquisition]] = {}
    stored_gb: dict[int, float] = {}

    events = []
    for a in acquisitions:
        events.append((a.time_s, 0, a))
    for c in contacts:
        events.append((c.start_s, 1, c))
    events.sort(key=lambda e: (e[0], e[1]))

    for time_s, kind, obj in events:
        if kind == 0:
            a: Acquisition = obj
            res.acquired += 1
            used = stored_gb.get(a.satellite, 0.0)
            if used + a.size_gb > storage_gb:
                res.dropped += 1
                # Occupancy is unchanged, but the spacecraft was full at this
                # instant and refused work. Without a sample here a saturated
                # stretch leaves no marks in the trace at all: it shows up as
                # a gap between the last acceptance and the next delivery,
                # which reads as missing data rather than as a full disk.
                res.storage_trace.append((time_s, a.satellite, used))
                continue
            stored_gb[a.satellite] = used + a.size_gb
            queues.setdefault(a.satellite, []).append(copy(a))
            res.peak_storage_gb = max(res.peak_storage_gb,
                                      stored_gb[a.satellite])
            res.storage_trace.append(
                (time_s, a.satellite, stored_gb[a.satellite]))
        else:
            c: Contact = obj
            res.contact_seconds += c.duration_s
            queue = queues.get(c.pass_.satellite)
            if not queue:
                continue

            station = stations[c.pass_.station]
            # One representative range per contact, taken at peak elevation.
            # Integrating rate along the pass would be more precise; this is
            # within a few percent and keeps the simulation cheap.
            rng = c.pass_.min_range_km
            rate_bps = (station.downlink_rate_mbps * 1e6
                        * link.rate_fraction(rng))

            budget_bits = rate_bps * c.duration_s
            t = c.start_s
            while budget_bits > 0 and queue:
                head = queue[0]
                take = min(budget_bits, head.bits_remaining)
                head.bits_remaining -= take
                budget_bits -= take
                t += take / rate_bps
                if head.bits_remaining <= 1e-6:
                    head.downlinked_at = t
                    res.latencies_s.append(head.latency_s)
                    res.downlinked += 1
                    res.downlinked_gb += head.size_gb
                    stored_gb[head.satellite] -= head.size_gb
                    queue.pop(0)
                    res.storage_trace.append(
                        (t, head.satellite, stored_gb[head.satellite]))

    # Whatever is still in a queue when the run ends never reached the
    # ground. Without this the ledger does not close: a simulation that ends
    # during a station outage reports neither a downlink nor a drop for that
    # data, and it silently disappears. A partially transmitted scene counts
    # as stranded in full, because half a scene is not a deliverable product
    # -- the bits already sent are wasted contact time, not delivered data.
    for queue in queues.values():
        for item in queue:
            res.stranded += 1
            res.stranded_gb += item.size_gb

    res.rejected_passes = len(rejected) if rejected else 0
    return res
"""
Downlink capacity, station contention and data latency for a LEO imaging
constellation.

The question this answers is not "how many passes do we get" -- that is just
geometry, and `orbits.py` already gives it. It is:

    given a tasking load, how old is the data by the time it reaches the
    ground, and what actually limits that -- contact time, link rate,
    onboard storage, or two satellites wanting the same antenna?

Latency, not raw capacity, is the number an imaging customer feels.
"""

from __future__ import annotations

import math
from copy import copy
from dataclasses import dataclass, field

from orbits import GroundStation, Pass

GB_TO_BITS = 8.0e9


# --------------------------------------------------------------------------
# Link model
# --------------------------------------------------------------------------

@dataclass
class LinkModel:
    """Elevation-dependent achievable rate.

    Received power falls as 1/range², so SNR does too. Throughput follows
    Shannon rather than SNR directly, which is why a pass at 10 degrees is
    not nearly as bad as the raw path loss suggests -- roughly half the
    zenith rate rather than a twentieth. Modelling this as a hard on/off
    mask above a threshold elevation (still common in quick studies) throws
    away a large part of real downlink capacity.
    """

    zenith_snr_db: float = 20.0
    reference_range_km: float = 550.0
    min_rate_fraction: float = 0.15

    def rate_fraction(self, slant_range_km: float) -> float:
        snr_ref = 10.0 ** (self.zenith_snr_db / 10.0)
        snr = snr_ref * (self.reference_range_km / slant_range_km) ** 2
        frac = math.log2(1.0 + snr) / math.log2(1.0 + snr_ref)
        return max(self.min_rate_fraction, min(1.0, frac))


# --------------------------------------------------------------------------
# Tasking
# --------------------------------------------------------------------------

@dataclass
class Acquisition:
    satellite: int
    time_s: float
    size_gb: float
    bits_remaining: float = 0.0
    downlinked_at: float | None = None

    def __post_init__(self):
        if self.bits_remaining == 0.0:
            self.bits_remaining = self.size_gb * GB_TO_BITS

    @property
    def latency_s(self) -> float | None:
        if self.downlinked_at is None:
            return None
        return self.downlinked_at - self.time_s


def build_tasking(
    n_satellites: int,
    duration_s: float,
    scenes_per_orbit: float,
    scene_size_gb: float,
    orbit_period_s: float = 5740.0,
) -> list[Acquisition]:
    """Evenly spaced acquisitions, as a nominal tasking plan would look.

    A real plan is bursty -- it clusters over land and over whatever the
    customer cares about this week. Even spacing is the optimistic case, and
    is called out as such in the README, because burstiness makes latency
    worse rather than better.
    """
    acqs = []
    interval = orbit_period_s / scenes_per_orbit
    for sat in range(n_satellites):
        # Offset each satellite so they do not all image simultaneously.
        t = interval * (sat / max(n_satellites, 1))
        while t < duration_s:
            acqs.append(Acquisition(sat, t, scene_size_gb))
            t += interval
    acqs.sort(key=lambda a: a.time_s)
    return acqs


# --------------------------------------------------------------------------
# Contact scheduling
# --------------------------------------------------------------------------

@dataclass
class Contact:
    pass_: Pass
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)


def schedule_contacts(
    passes: list[Pass],
    setup_s: float = 60.0,
    teardown_s: float = 30.0,
) -> tuple[list[Contact], list[Pass]]:
    """Greedy first-come-first-served scheduling with conflict rejection.

    Two constraints, both real: a satellite has one downlink antenna, and a
    ground station antenna serves one satellite at a time. Setup and teardown
    bracket each contact, representing acquisition of signal and the slew to
    the next target.

    Greedy FCFS is deliberately simple and is not optimal -- a scheduler that
    looked ahead and preferred high-elevation passes would do better. The gap
    between this and optimal is itself a result worth knowing, so the
    rejected list is returned rather than discarded.
    """
    sat_busy_until: dict[int, float] = {}
    station_busy_until: dict[str, float] = {}
    accepted: list[Contact] = []
    rejected: list[Pass] = []

    for p in sorted(passes, key=lambda x: x.start_s):
        usable_start = p.start_s + setup_s
        usable_end = p.end_s - teardown_s
        if usable_end <= usable_start:
            rejected.append(p)
            continue

        if (usable_start < sat_busy_until.get(p.satellite, -1e18)
                or usable_start < station_busy_until.get(p.station, -1e18)):
            rejected.append(p)
            continue

        accepted.append(Contact(p, usable_start, usable_end))
        sat_busy_until[p.satellite] = p.end_s
        station_busy_until[p.station] = p.end_s

    return accepted, rejected


# --------------------------------------------------------------------------
# Simulation
# --------------------------------------------------------------------------

@dataclass
class SimResult:
    latencies_s: list[float] = field(default_factory=list)
    dropped: int = 0
    acquired: int = 0
    downlinked: int = 0
    peak_storage_gb: float = 0.0
    storage_trace: list[tuple[float, int, float]] = field(default_factory=list)
    contact_seconds: float = 0.0
    rejected_passes: int = 0
    downlinked_gb: float = 0.0
    stranded: int = 0
    stranded_gb: float = 0.0

    def storage_trace_for(self, satellite: int) -> list[tuple[float, float]]:
        """Onboard occupancy history of one spacecraft, as (time_s, stored_gb).

        The raw trace interleaves every satellite into a single time-ordered
        list, so for anything but a one-satellite run the combined sequence
        looks like a meaningless sawtooth. Filter it per spacecraft before
        plotting or integrating it.
        """
        return [(t, gb) for t, sat, gb in self.storage_trace if sat == satellite]

    def percentile(self, q: float) -> float:
        if not self.latencies_s:
            return float("nan")
        s = sorted(self.latencies_s)
        k = (len(s) - 1) * q
        lo, hi = math.floor(k), math.ceil(k)
        if lo == hi:
            return s[int(k)]
        return s[lo] * (hi - k) + s[hi] * (k - lo)


def simulate(
    acquisitions: list[Acquisition],
    contacts: list[Contact],
    stations: dict[str, GroundStation],
    link: LinkModel,
    storage_gb: float,
    rejected: list[Pass] | None = None,
) -> SimResult:
    """Event-driven walk through acquisitions and contacts in time order.

    Each satellite holds a FIFO queue. Oldest data goes down first, which is
    the right policy when latency is the metric. When storage fills, new
    acquisitions are dropped rather than overwriting old ones -- the
    conservative choice, and it makes storage pressure visible in the drop
    count instead of hiding it in the latency tail. Each queue owns its
    transfer state, so callers can replay the same acquisition plan.
    """
    res = SimResult()
    queues: dict[int, list[Acquisition]] = {}
    stored_gb: dict[int, float] = {}

    events = []
    for a in acquisitions:
        events.append((a.time_s, 0, a))
    for c in contacts:
        events.append((c.start_s, 1, c))
    events.sort(key=lambda e: (e[0], e[1]))

    for time_s, kind, obj in events:
        if kind == 0:
            a: Acquisition = obj
            res.acquired += 1
            used = stored_gb.get(a.satellite, 0.0)
            if used + a.size_gb > storage_gb:
                res.dropped += 1
                # Occupancy is unchanged, but the spacecraft was full at this
                # instant and refused work. Without a sample here a saturated
                # stretch leaves no marks in the trace at all: it shows up as
                # a gap between the last acceptance and the next delivery,
                # which reads as missing data rather than as a full disk.
                res.storage_trace.append((time_s, a.satellite, used))
                continue
            stored_gb[a.satellite] = used + a.size_gb
            queues.setdefault(a.satellite, []).append(copy(a))
            res.peak_storage_gb = max(res.peak_storage_gb,
                                      stored_gb[a.satellite])
            res.storage_trace.append(
                (time_s, a.satellite, stored_gb[a.satellite]))
        else:
            c: Contact = obj
            res.contact_seconds += c.duration_s
            queue = queues.get(c.pass_.satellite)
            if not queue:
                continue

            station = stations[c.pass_.station]
            # One representative range per contact, taken at peak elevation.
            # Integrating rate along the pass would be more precise; this is
            # within a few percent and keeps the simulation cheap.
            rng = c.pass_.min_range_km
            rate_bps = (station.downlink_rate_mbps * 1e6
                        * link.rate_fraction(rng))

            budget_bits = rate_bps * c.duration_s
            t = c.start_s
            while budget_bits > 0 and queue:
                head = queue[0]
                take = min(budget_bits, head.bits_remaining)
                head.bits_remaining -= take
                budget_bits -= take
                t += take / rate_bps
                if head.bits_remaining <= 1e-6:
                    head.downlinked_at = t
                    res.latencies_s.append(head.latency_s)
                    res.downlinked += 1
                    res.downlinked_gb += head.size_gb
                    stored_gb[head.satellite] -= head.size_gb
                    queue.pop(0)
                    res.storage_trace.append(
                        (t, head.satellite, stored_gb[head.satellite]))

    # Whatever is still in a queue when the run ends never reached the
    # ground. Without this the ledger does not close: a simulation that ends
    # during a station outage reports neither a downlink nor a drop for that
    # data, and it silently disappears. A partially transmitted scene counts
    # as stranded in full, because half a scene is not a deliverable product
    # -- the bits already sent are wasted contact time, not delivered data.
    for queue in queues.values():
        for item in queue:
            res.stranded += 1
            res.stranded_gb += item.size_gb

    res.rejected_passes = len(rejected) if rejected else 0
    return res
"""
Downlink capacity, station contention and data latency for a LEO imaging
constellation.

The question this answers is not "how many passes do we get" -- that is just
geometry, and `orbits.py` already gives it. It is:

    given a tasking load, how old is the data by the time it reaches the
    ground, and what actually limits that -- contact time, link rate,
    onboard storage, or two satellites wanting the same antenna?

Latency, not raw capacity, is the number an imaging customer feels.
"""

from __future__ import annotations

import math
from copy import copy
from dataclasses import dataclass, field

from orbits import GroundStation, Pass

GB_TO_BITS = 8.0e9


# --------------------------------------------------------------------------
# Link model
# --------------------------------------------------------------------------

@dataclass
class LinkModel:
    """Elevation-dependent achievable rate.

    Received power falls as 1/range², so SNR does too. Throughput follows
    Shannon rather than SNR directly, which is why a pass at 10 degrees is
    not nearly as bad as the raw path loss suggests -- roughly half the
    zenith rate rather than a twentieth. Modelling this as a hard on/off
    mask above a threshold elevation (still common in quick studies) throws
    away a large part of real downlink capacity.
    """

    zenith_snr_db: float = 20.0
    reference_range_km: float = 550.0
    min_rate_fraction: float = 0.15

    def rate_fraction(self, slant_range_km: float) -> float:
        snr_ref = 10.0 ** (self.zenith_snr_db / 10.0)
        snr = snr_ref * (self.reference_range_km / slant_range_km) ** 2
        frac = math.log2(1.0 + snr) / math.log2(1.0 + snr_ref)
        return max(self.min_rate_fraction, min(1.0, frac))


# --------------------------------------------------------------------------
# Tasking
# --------------------------------------------------------------------------

@dataclass
class Acquisition:
    satellite: int
    time_s: float
    size_gb: float
    bits_remaining: float = 0.0
    downlinked_at: float | None = None

    def __post_init__(self):
        if self.bits_remaining == 0.0:
            self.bits_remaining = self.size_gb * GB_TO_BITS

    @property
    def latency_s(self) -> float | None:
        if self.downlinked_at is None:
            return None
        return self.downlinked_at - self.time_s


def build_tasking(
    n_satellites: int,
    duration_s: float,
    scenes_per_orbit: float,
    scene_size_gb: float,
    orbit_period_s: float = 5740.0,
) -> list[Acquisition]:
    """Evenly spaced acquisitions, as a nominal tasking plan would look.

    A real plan is bursty -- it clusters over land and over whatever the
    customer cares about this week. Even spacing is the optimistic case, and
    is called out as such in the README, because burstiness makes latency
    worse rather than better.
    """
    acqs = []
    interval = orbit_period_s / scenes_per_orbit
    for sat in range(n_satellites):
        # Offset each satellite so they do not all image simultaneously.
        t = interval * (sat / max(n_satellites, 1))
        while t < duration_s:
            acqs.append(Acquisition(sat, t, scene_size_gb))
            t += interval
    acqs.sort(key=lambda a: a.time_s)
    return acqs


# --------------------------------------------------------------------------
# Contact scheduling
# --------------------------------------------------------------------------

@dataclass
class Contact:
    pass_: Pass
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)


def schedule_contacts(
    passes: list[Pass],
    setup_s: float = 60.0,
    teardown_s: float = 30.0,
) -> tuple[list[Contact], list[Pass]]:
    """Greedy first-come-first-served scheduling with conflict rejection.

    Two constraints, both real: a satellite has one downlink antenna, and a
    ground station antenna serves one satellite at a time. Setup and teardown
    bracket each contact, representing acquisition of signal and the slew to
    the next target.

    Greedy FCFS is deliberately simple and is not optimal -- a scheduler that
    looked ahead and preferred high-elevation passes would do better. The gap
    between this and optimal is itself a result worth knowing, so the
    rejected list is returned rather than discarded.
    """
    sat_busy_until: dict[int, float] = {}
    station_busy_until: dict[str, float] = {}
    accepted: list[Contact] = []
    rejected: list[Pass] = []

    for p in sorted(passes, key=lambda x: x.start_s):
        usable_start = p.start_s + setup_s
        usable_end = p.end_s - teardown_s
        if usable_end <= usable_start:
            rejected.append(p)
            continue

        if (usable_start < sat_busy_until.get(p.satellite, -1e18)
                or usable_start < station_busy_until.get(p.station, -1e18)):
            rejected.append(p)
            continue

        accepted.append(Contact(p, usable_start, usable_end))
        sat_busy_until[p.satellite] = p.end_s
        station_busy_until[p.station] = p.end_s

    return accepted, rejected


# --------------------------------------------------------------------------
# Simulation
# --------------------------------------------------------------------------

@dataclass
class SimResult:
    latencies_s: list[float] = field(default_factory=list)
    dropped: int = 0
    acquired: int = 0
    downlinked: int = 0
    peak_storage_gb: float = 0.0
    storage_trace: list[tuple[float, float]] = field(default_factory=list)
    contact_seconds: float = 0.0
    rejected_passes: int = 0
    downlinked_gb: float = 0.0
    stranded: int = 0
    stranded_gb: float = 0.0

    def percentile(self, q: float) -> float:
        if not self.latencies_s:
            return float("nan")
        s = sorted(self.latencies_s)
        k = (len(s) - 1) * q
        lo, hi = math.floor(k), math.ceil(k)
        if lo == hi:
            return s[int(k)]
        return s[lo] * (hi - k) + s[hi] * (k - lo)


def simulate(
    acquisitions: list[Acquisition],
    contacts: list[Contact],
    stations: dict[str, GroundStation],
    link: LinkModel,
    storage_gb: float,
    rejected: list[Pass] | None = None,
) -> SimResult:
    """Event-driven walk through acquisitions and contacts in time order.

    Each satellite holds a FIFO queue. Oldest data goes down first, which is
    the right policy when latency is the metric. When storage fills, new
    acquisitions are dropped rather than overwriting old ones -- the
    conservative choice, and it makes storage pressure visible in the drop
    count instead of hiding it in the latency tail. Each queue owns its
    transfer state, so callers can replay the same acquisition plan.
    """
    res = SimResult()
    queues: dict[int, list[Acquisition]] = {}
    stored_gb: dict[int, float] = {}

    events = []
    for a in acquisitions:
        events.append((a.time_s, 0, a))
    for c in contacts:
        events.append((c.start_s, 1, c))
    events.sort(key=lambda e: (e[0], e[1]))

    for time_s, kind, obj in events:
        if kind == 0:
            a: Acquisition = obj
            res.acquired += 1
            used = stored_gb.get(a.satellite, 0.0)
            if used + a.size_gb > storage_gb:
                res.dropped += 1
                continue
            stored_gb[a.satellite] = used + a.size_gb
            queues.setdefault(a.satellite, []).append(copy(a))
            res.peak_storage_gb = max(res.peak_storage_gb,
                                      stored_gb[a.satellite])
            res.storage_trace.append((time_s, stored_gb[a.satellite]))
        else:
            c: Contact = obj
            res.contact_seconds += c.duration_s
            queue = queues.get(c.pass_.satellite)
            if not queue:
                continue

            station = stations[c.pass_.station]
            # One representative range per contact, taken at peak elevation.
            # Integrating rate along the pass would be more precise; this is
            # within a few percent and keeps the simulation cheap.
            rng = c.pass_.min_range_km
            rate_bps = (station.downlink_rate_mbps * 1e6
                        * link.rate_fraction(rng))

            budget_bits = rate_bps * c.duration_s
            t = c.start_s
            while budget_bits > 0 and queue:
                head = queue[0]
                take = min(budget_bits, head.bits_remaining)
                head.bits_remaining -= take
                budget_bits -= take
                t += take / rate_bps
                if head.bits_remaining <= 1e-6:
                    head.downlinked_at = t
                    res.latencies_s.append(head.latency_s)
                    res.downlinked += 1
                    res.downlinked_gb += head.size_gb
                    stored_gb[head.satellite] -= head.size_gb
                    queue.pop(0)
                    res.storage_trace.append(
                        (t, stored_gb[head.satellite]))

    # Whatever is still in a queue when the run ends never reached the
    # ground. Without this the ledger does not close: a simulation that ends
    # during a station outage reports neither a downlink nor a drop for that
    # data, and it silently disappears. A partially transmitted scene counts
    # as stranded in full, because half a scene is not a deliverable product
    # -- the bits already sent are wasted contact time, not delivered data.
    for queue in queues.values():
        for item in queue:
            res.stranded += 1
            res.stranded_gb += item.size_gb

    res.rejected_passes = len(rejected) if rejected else 0
    return res

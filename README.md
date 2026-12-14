# LEO imaging constellation: downlink capacity and data latency

A ground-segment model for a sun-synchronous imaging constellation. SGP4
propagation, real station geometry, antenna contention, and a FIFO data queue,
built to answer the question an imaging customer actually asks:

**How old is the data by the time it reaches the ground, and what is making it
that old?**

## The result worth arguing about

Adding satellites makes latency *worse*, not better, past about four
spacecraft on a six-station network:

| satellites | median latency | 95th percentile | passes available | contacts used | lost to conflict |
|---|---|---|---|---|---|
| 1  | 87 min  | 164 min | 146  | 108 | 38 (26%) |
| 2  | 76 min  | 162 min | 285  | 211 | 74 (26%) |
| 4  | **73 min** | 162 min | 570  | 422 | 148 (26%) |
| 6  | 93 min  | 174 min | 856  | 605 | 251 (29%) |
| 8  | 148 min | 262 min | 1148 | 771 | 377 (33%) |
| 12 | 371 min | 672 min | 1712 | 910 | 802 (47%) |

The number of visible passes keeps rising linearly with the constellation.
The number of *usable* contacts flattens out, because a ground station
antenna serves one spacecraft at a time and a spacecraft talks to one station
at a time. By twelve satellites, nearly half of all geometric opportunities
are thrown away on contention, and every scene waits behind a longer queue.

The constraint is the ground segment, not the space segment. A twelve-
satellite constellation on this network is paying for revisit it cannot
deliver to the customer, and the fix is antennas, not spacecraft.

Contention is not spread evenly. Svalbard sees the most passes and therefore
loses the most to conflict — 153 rejected against 90 used — while Dubai sits
almost idle because a near-polar orbit rarely reaches it.

## Two more results

**Mid-latitude stations are worth less than they look.** Adding Dubai and the
two southern stations to a three-station polar network improves median
latency from 117 to 93 minutes and adds 4 contact-hours over three days. Real,
but modest: a sun-synchronous orbit is geometrically biased toward the poles,
and that is where the capacity is.

**Latency does not degrade gracefully.** Between six and eight scenes per
orbit per satellite, median latency goes from 93 minutes to 458 and the system
starts dropping acquisitions for lack of storage. That is the signature of a
queue crossing its service rate; there is no gentle slope to operate on, and a
system tuned to sit just below the knee has no margin for a station outage.

| scenes/orbit/sat | median | p95 | dropped |
|---|---|---|---|
| 2  | 31 min  | 83 min   | 0% |
| 4  | 42 min  | 115 min  | 0% |
| 6  | 93 min  | 174 min  | 0% |
| 8  | 458 min | 787 min  | 1.5% |
| 10 | 736 min | 976 min  | 20.5% |
| 14 | 856 min | 1006 min | 43.0% |

## Reference case

| | |
|---|---|
| Orbit | 550 km sun-synchronous (i = 97.59°, computed from the J2 node rate) |
| Simulation | 3 days, SGP4 propagation, 20 s sampling with bisected pass edges |
| Scene size | 4 GB |
| Onboard storage | 256 GB per satellite |
| Stations | Svalbard, Tromsø, Inuvik, Punta Arenas, Awarua, Dubai |
| Station rate | 300 Mbps (400 at Svalbard) at zenith, Shannon-scaled with range |
| Contact overhead | 60 s setup, 30 s teardown |

## What the model does

**Propagation is real SGP4**, not a circular-orbit approximation, with
satellites built from classical elements rather than a committed TLE file —
a TLE in a repository is stale within a week. `load_tle_file()` takes real
elements when you have fresh ones. Validation: the computed sun-synchronous
inclination at 550 km is 97.593°, the orbital period matches the analytic
two-body value to within 1 second, and Svalbard sees 13 of ~15 revolutions
per day, which is the expected behaviour for a polar station.

**Pass edges are refined by bisection.** A 20 s coarse step cannot miss a LEO
pass, but it puts each edge up to 20 s out, and contact time gets multiplied
by a data rate — a systematic truncation of every window would bias the whole
capacity result.

**The link is Shannon-scaled, not a hard mask.** SNR falls as 1/range², but
throughput follows log₂(1+SNR), so a 10° pass delivers roughly half the
zenith rate rather than a twentieth. Treating low passes as unusable throws
away a large and real part of downlink capacity.

**Contention is modelled explicitly.** Greedy first-come-first-served, one
antenna per station, one downlink per spacecraft, with rejected passes
counted rather than discarded.

## Limitations

1. **The scheduler is greedy FCFS and is not optimal.** A planner that looked
   ahead and preferred high-elevation passes would recover part of the
   contention loss, so the "more satellites hurts" effect above is an upper
   bound on the damage. The size of that gap is the obvious next study and
   the honest reason not to over-read the twelve-satellite number.
2. **Tasking is evenly spaced.** Real tasking clusters over land and over
   whatever the customer wants this week. Burstiness makes latency worse, so
   these figures are optimistic.
3. **One rate per contact**, taken at closest approach, rather than
   integrating the rate profile along the pass. Worth a few percent.
4. **No weather.** X-band is mostly fine; a Ka-band system would lose
   contacts to rain fade and would need an availability model.
5. **No station outages, no maintenance windows, no eclipse or thermal
   duty-cycle limits on imaging.**
6. TEME→ECEF ignores polar motion and the equation of the equinoxes — a few
   hundred metres of ground position, irrelevant for access windows,
   relevant if you tried to use this for pointing.

## Running it

```bash
pip install -r requirements.txt
python run_study.py
```

Prints the four summary tables above and writes four SVG figures into
`results/`, and takes a couple of minutes. The figures are generated rather
than committed, so they always match the code that produced them.

## Files

| file | what it is |
|---|---|
| `orbits.py` | SGP4 setup, frame conversion, station geometry, pass finding |
| `downlink.py` | link model, tasking, contact scheduling, queue simulation |
| `run_study.py` | the four studies and their figures |

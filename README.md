# LEO imaging constellation: downlink capacity and data latency

[![checks](https://github.com/sallyrabbara/leo-downlink-latency/actions/workflows/linux-study.yml/badge.svg)](https://github.com/sallyrabbara/leo-downlink-latency/actions/workflows/linux-study.yml)
[![licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)

A ground-segment model for a sun-synchronous imaging constellation. SGP4
propagation, real station geometry, antenna contention, and a FIFO data queue,
built to answer the question an imaging customer actually asks:

**How old is the data by the time it reaches the ground, and what is making it
that old?**

## Replay incident: the second run delivered an image too early

A repeatability check exposed a queue-state defect. In this synthetic case a 1 GB image is acquired at time zero. Contact opens at 20 s at a fixed 800 Mb/s. Sending 8 gigabits takes 10 s, so the earliest delivery is **30 s**. Replaying the same plan used to report **20 s**, as if the entire image had arrived the moment contact opened.

| Test case | Expected delivery | Before fix, on replay | After fix, on replay |
|---|---:|---:|---:|
| One contact from 20–35 s | 30 s | 20 s | 30 s |
| Contact from 20–25 s, then 40–50 s | 45 s | 25 s | 45 s |

**Diagnosis.** The simulator put the caller’s image object directly into its FIFO queue. A run reduced the number of bits on that object. The next run inherited the earlier transfer. In the split-contact case, the first five seconds can transmit only half the image. Delivery must wait for the second contact.

**Shift handover.** Treat earlier comparisons that reused the same acquisition objects as suspect. Rerun those comparisons with the fix. Each queue now owns its transfer state. A partial scene remains in the queue between contacts within a run, and a new run starts from the supplied plan. The tests also check that a run with no completed delivery reports an undefined median.

From the Linux environment below, run `.venv/bin/python -m unittest discover -v -p 'test_*.py'`. [Replay tests](test_replay.py) · [Outage tests](test_outage.py) · [Baseline failure](https://github.com/sallyrabbara/leo-downlink-latency/actions/runs/49552867114) · [Ubuntu run after the fix](https://github.com/sallyrabbara/leo-downlink-latency/actions/runs/49552960710)

## Constellation size and delivery latency

Across the six constellation sizes tested on this six-station network, four spacecraft had the lowest median delivery latency (73 min). The 95th percentile was 162 min for both the two- and four-spacecraft runs. The table reports simulated outcomes over three days.

| satellites | median latency | 95th percentile | passes available | contacts used | lost to conflict |
|---|---|---|---|---|---|
| 1  | 87 min  | 164 min | 146  | 108 | 38 (26%) |
| 2  | 75 min  | 162 min | 285  | 211 | 74 (26%) |
| 4  | **73 min** | 162 min | 570  | 422 | 148 (26%) |
| 6  | 93 min  | 174 min | 856  | 605 | 251 (29%) |
| 8  | 148 min | 262 min | 1148 | 771 | 377 (33%) |
| 12 | 371 min | 672 min | 1712 | 910 | 802 (47%) |

**Every row above uses one constellation geometry, and that turns out to matter more
than the fleet size does.** `run_case` built `n_sats // 2` planes of two satellites at
550 km with no phasing offset, and nothing ever varied it. Searching the geometry
properly cuts the twelve-satellite median from 368 min to 39 min. See
[The geometry was never varied](#the-geometry-was-never-varied).

### What the median leaves out

A latency is only recorded for a scene that reaches the ground, so every
figure in the table above describes the delivered subset and is silent about
the rest. Over a fixed three-day window some data is still on board when the
run ends. Counting it changes how the larger constellations read:

| satellites | acquired | delivered | still on board at the end |
|---|---|---|---|
| 1 | 271 | 268 | 3 (1.1%) |
| 6 | 1626 | 1598 | 28 (1.7%) |
| 12 | 3252 | 2735 | **517 (15.9%)** |

`run_study.py` reports stranded scenes next to dropped ones for this
reason. Dropped stays at 0.0% across every constellation size here, so a
drop-only summary would report no loss at all.

The twelve-spacecraft case does not merely deliver late at a 371 min median.
About one scene in six never arrives inside the window at all, and those are
by construction the ones that waited longest, so they are exactly the scenes
the median excludes. The direction of the headline result is unchanged — the
ground segment, not the space segment, is the constraint — but the size of
the penalty is understated by reading latency alone.

`simulate` now reports `stranded` and `stranded_gb` alongside `downlinked`
and `dropped`, so every acquisition lands in exactly one of three states and
the ledger closes: `acquired == downlinked + dropped + stranded`. A partially
transmitted scene counts as stranded in full, because half a scene is not a
deliverable product. [Outage tests](test_outage.py) assert that ledger, check
that nothing is timestamped as delivered inside a synthetic no-contact
interval, and pin the FIFO ordering the reconstruction depends on.

From four to twelve spacecraft, available passes rose from 570 to 1,712, while scheduled contacts rose from 422 to 910. The scheduler rejected 47% of candidate passes at twelve spacecraft, up from 26% at four. Median latency rose from 73 to 371 min. These counts distinguish a geometric opportunity from a contact the antennas can actually serve.

In the station breakdown, Svalbard recorded 153 rejected passes and 90 scheduled contacts. Dubai had fewer opportunities in this simulation. To test whether a second antenna would relieve the bottleneck, rerun the same mission with antenna capacity as the only changed input.

## Ground network and acquisition rate

**Station coverage.** Expanding the three-station network to six stations reduced median latency from 117 to 93 min and added four contact-hours over three days. This comparison measures the combined effect of adding three sites. It does not isolate the effect of any one station or its latitude.

**Onboard storage.** Raising acquisitions from six to eight scenes per orbit per satellite increased median latency from 93 to 458 min. The share of dropped scenes rose from zero to 1.5%. Report both measures together because undelivered scenes cannot have an observed delivery time.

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

## What the antenna time costs

The study picks six ground stations and never says why six, or why those six.
`economics.py` puts published AWS Ground Station rates against the simulated
contact time. Wideband X-band is **$22/min on demand, $10/min reserved**.

| sats | contact | on demand | $/scene delivered | median |
|---|---|---|---|---|
| 1 | 11.3 h | $14,915 | $56 | 87 min |
| 4 | 44.9 h | $59,271 | $56 | 73 min |
| 6 | 65.9 h | $86,990 | $54 | 93 min |
| 12 | 103.0 h | $135,908 | $50 | 371 min |

Cost per delivered scene is nearly flat, so **ground cost is not what makes a
large constellation hard**. Latency is. Twelve spacecraft cost 2.3x the
antenna spend of four and deliver at five times the median.

At six spacecraft the network runs about **$10.6M a year on demand, $4.8M
reserved** — antenna time only, no spacecraft, launch, processing, licensing
or staff. Treat it as a floor.

### The binding constraint is antennas, not sites

| station | used | lost to conflict | hours | cost | mean elevation |
|---|---|---|---|---|---|
| **Svalbard** | 90 | **153** | 11.0 h | $14,498 | **47.2°** |
| Tromso | 114 | 75 | 12.6 h | $16,666 | 28.7° |
| Inuvik | 161 | 19 | 18.5 h | $24,378 | 31.6° |
| Punta Arenas | 101 | 1 | 10.7 h | $14,151 | 29.8° |
| Awarua | 86 | 2 | 9.0 h | $11,928 | 29.4° |
| Dubai | 53 | 1 | 4.1 h | $5,370 | 33.9° |

Svalbard discards more geometry than it uses, and at 47.2° mean elevation
those are the best passes in the network. It accounts for **61% of every
contact the network loses**. That suggested a second antenna at a site
already built should beat a seventh site, since the antenna competes for
nothing. `antennas.py` tests that rather than leaving it asserted, and the
answer is only half what was claimed — see below.

Dubai is the opposite signature: cheap, and contended once in three days.
That is what a site a sun-synchronous constellation barely passes over looks
like. It earns its keep without relieving anything.

### Is 300 Mb/s fair?

Nothing here justified the assumed link rate either. Flown X-band payload
downlinks: Sentinel-2 at 560 Mb/s, Sentinel-1/-3 at 520, the Landsat Ground
Network at roughly 384. The model's 300 Mb/s is below all of them, so its
latency figures are **pessimistic rather than optimistic** — the safer
direction for a capacity study. The X-band Earth-exploration allocation is
8025–8400 MHz, 375 MHz shared across operators, so a faster link is not
simply there for the asking.

## Another antenna, or another site?

The scheduler modelled exactly one antenna per station, so the question could
not be put to it. It now takes an antenna count per site, and `antennas.py`
runs the comparison against a real seventh candidate (Fairbanks, the Alaska
Satellite Facility).

**Twelve satellites**, where contention is worst:

| case | median | stranded | cost | min saved per $1k |
|---|---|---|---|---|
| baseline: 6 sites, 1 antenna | 370.9 min | 517 | $135,908 | — |
| **A: 2nd antenna at Svalbard** | **183.4 min** | **143** | $151,389 | **12.1** |
| B: 7th site (Fairbanks) | 166.2 min | 199 | $158,549 | 9.0 |
| A2: 3 antennas at Svalbard | 99.0 min | 102 | $160,774 | 10.9 |
| A3: 2nd at the busiest three | **90.9 min** | **81** | $173,662 | 7.4 |

**One extra antenna at Svalbard halves the median** — 371 to 183 min — and
cuts stranded scenes from 517 to 143. It is the largest single result in this
repository, and it buys no new geometry at all: it stops the network throwing
away passes it already had.

**The earlier claim was too strong, though.** At six satellites the seventh
site gives the better absolute median (74.0 against 77.5 min), because a
lightly contended network values new geometry above relieved geometry. The
antenna wins on cost-efficiency at both sizes, and the absolute gap nearly
closes by twelve — 166.2 against 183.4 min, for 46% more spend.

One caveat the cost column cannot carry: antenna time bills the same per
minute wherever it is served, so this compares operating expenditure and says
nothing about capital. Building a second antenna at an existing site and a
first antenna at a new site are not the same project, and nothing here models
construction.

## The geometry was never varied

`constellation.py` enumerates the Walker design space that the study above never
entered: the number of planes, the phasing offset between them, the altitude, and
the span over which planes are spread in RAAN. 985 designs across three fleet sizes,
each run through the same pipeline as every other number here.

| fleet | baseline median | best found | change | stranded, best |
|---|---|---|---|---|
| 6  | 91.6 min   | 38.5 min | —58% | 1.2% |
| 12 | 367.8 min  | 38.8 min | —89% | 1.1% |
| 24 | 1045.9 min | 60.8 min | —94% | 1.3% |

The baseline at twelve satellites strands 15.9% of everything it collects. The best
design strands 1.1% and keeps the same six planes of two — only the phasing and the
altitude differ.

### So it was mostly the geometry, not saturation

Growing the fleet from 6 to 24 costs **11.4×** in median latency on the baseline
geometry, and **1.6×** once each size is allowed its own best geometry. Saturation is
real — it does not fall to 1.0× — but it is a far smaller effect than the table at the
top of this README implies. The headline there is a statement about one arrangement
of satellites, not about constellation size.

### Which change did the work

| twelve satellites | median | vs baseline |
|---|---|---|
| baseline `6×2 F=0 550 km` | 367.8 min | — |
| altitude only, 700 km | 136.2 min | 2.7× |
| **phasing only, F=2** | **77.2 min** | **4.8×** |
| both | 38.8 min | 9.5× |

Phasing is the larger of the two and it costs nothing: it is where each satellite
sits within its plane, not what you buy or launch. With `F=0` every plane runs in
lockstep, so satellites reach the high-latitude stations together and queue for the
same passes. `results/ground_track.svg` shows it — on the baseline all twelve start
dots sit on the equator in six overlapping pairs; phased, they are spread from —60° to +60°.

### Why there is no genetic algorithm here

P must divide T, F is an integer below P, and altitude and RAAN span discretise, so
the whole space is 985 designs — smaller than one generation of a decent population.
Enumerating it exhaustively gives the true optimum over that discretisation for less
compute than an evolutionary search would spend getting somewhere nearby with no
bound on how close.

### The metric could have been gamed

`latencies_s` records delivered scenes only, so ranking designs on it alone rewards
one that throws data away. Stranded scenes therefore enter the statistic at the time
they had already been waiting when the run ended, and any design stranding more than
5% of what it acquired is reported but cannot be selected. That waiting time is a
lower bound, which is why the stranding limit is applied separately rather than
trusted to the latency number.

Search runs at a 60 s propagation step, about 1% on the percentiles; every winner is
re-evaluated at the 20 s step used everywhere else, and that is what is reported
above.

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

## Reproduce the study on Linux

The reference workflow uses Ubuntu 24.04 and Python 3.12. The study runs headlessly and prints four summary tables. From a terminal with Git, Python 3.12 and the Python venv module installed, run:

```bash
git clone https://github.com/sallyrabbara/leo-downlink-latency.git
cd leo-downlink-latency
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run_study.py
```

Open `results/latency_vs_satellites.svg` to compare median and 95th-percentile latency across constellation sizes. The other three SVGs cover station networks, acquisition rate and antenna utilisation.

The [Linux study workflow](https://github.com/sallyrabbara/leo-downlink-latency/actions/workflows/linux-study.yml) runs the same script after code or dependency changes. It parses all four SVGs and publishes them with the console tables in the **leo-downlink-study** artifact. This checks execution and figure generation. The [model limitations](#limitations) describe how to interpret the simulated results.

## Files

| file | what it is |
|---|---|
| `orbits.py` | SGP4 setup, frame conversion, station geometry, pass finding |
| `downlink.py` | link model, tasking, contact scheduling, queue simulation |
| `run_study.py` | the four studies and their figures |
| `verify.py` | reproduces every number quoted above from a clean run; exits non-zero on drift |
| `economics.py` | published antenna prices against the simulated contact time; its own checks |
| `antennas.py` | another antenna or another site? runs both; its own checks |
| `constellation.py` | searches the Walker geometry the study never varied; its own checks |

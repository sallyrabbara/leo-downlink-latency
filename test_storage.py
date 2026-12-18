"""Onboard storage accounting: the peak, and the occupancy history.

Two separate things are checked here.

The first is that `peak_storage_gb` really is the highest occupancy reached.
It is sampled only when an acquisition is accepted, which looks like it might
miss a spacecraft that sits full for a long stretch while refusing work. It
does not: occupancy only ever rises at an acceptance and falls at a delivery,
so the maximum is always attained immediately after some acceptance. The
first test pins that argument down with the case that would break it.

The second is `storage_trace`, which did miss something. It is one
time-ordered list covering every spacecraft, so for a multi-satellite run the
combined sequence is uninterpretable unless each sample says which spacecraft
it belongs to.

As in the outage tests, the station sits at the link model's reference range,
so the rate is exactly 800 Mbps and a 1 GB scene takes exactly 10 s.
"""

import unittest

from downlink import GB_TO_BITS, Acquisition, Contact, LinkModel, simulate
from orbits import GroundStation, Pass

RATE_MBPS = 800.0
SECONDS_PER_GB = GB_TO_BITS / (RATE_MBPS * 1e6)  # exactly 10 s


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.station = GroundStation('TEST', 0.0, 0.0,
                                     downlink_rate_mbps=RATE_MBPS)
        self.stations = {self.station.name: self.station}
        self.link = LinkModel()

    def contact(self, satellite, start, end):
        window = Pass(satellite, self.station.name, start, end, 90.0,
                      self.link.reference_range_km)
        return Contact(window, start, end)

    def run_sim(self, plan, contacts, storage_gb=100.0):
        return simulate(plan, contacts, self.stations, self.link, storage_gb)

    # -- the peak --------------------------------------------------------

    def test_peak_storage_is_the_true_maximum_even_while_saturated(self):
        """A spacecraft that fills up and then refuses work still reports 5 GB.

        Twelve 1 GB scenes arrive against 5 GB of storage with no contact
        ever. Occupancy climbs to 5 GB on the fifth acceptance and stays
        there while the remaining seven are refused. Sampling only on
        acceptance is sufficient precisely because occupancy never rises
        anywhere else.
        """
        plan = [Acquisition(0, 100.0 * i, 1.0) for i in range(12)]
        res = self.run_sim(plan, contacts=[], storage_gb=5.0)

        self.assertEqual(res.dropped, 7)
        self.assertEqual(res.stranded, 5)
        self.assertAlmostEqual(res.peak_storage_gb, 5.0)
        occupancies = [gb for _, gb in res.storage_trace_for(0)]
        self.assertAlmostEqual(res.peak_storage_gb, max(occupancies))

    def test_peak_matches_the_trace_when_storage_rises_and_falls(self):
        """Peak must survive a drain and a refill, not just a monotone climb."""
        plan = [Acquisition(0, 0.0, 1.0), Acquisition(0, 10.0, 1.0),
                Acquisition(0, 20.0, 1.0),          # 3 GB on board
                Acquisition(0, 400.0, 1.0), Acquisition(0, 410.0, 1.0)]
        # One contact long enough for two scenes, between the two bursts.
        res = self.run_sim(plan, [self.contact(0, 100.0,
                                               100.0 + 2 * SECONDS_PER_GB)])

        self.assertAlmostEqual(res.peak_storage_gb, 3.0)
        self.assertAlmostEqual(
            res.peak_storage_gb,
            max(gb for _, gb in res.storage_trace_for(0)))

    # -- the trace -------------------------------------------------------

    def test_trace_identifies_the_spacecraft_each_sample_belongs_to(self):
        """Two spacecraft filling at different rates stay separable.

        Satellite 0 takes two 1 GB scenes, satellite 1 takes two 3 GB scenes.
        Interleaved in one list without a satellite column the occupancies
        read 1, 3, 2, 6, which is not a curve either spacecraft followed.
        """
        plan = [Acquisition(0, 0.0, 1.0), Acquisition(1, 10.0, 3.0),
                Acquisition(0, 20.0, 1.0), Acquisition(1, 30.0, 3.0)]
        res = self.run_sim(plan, contacts=[])

        for sample in res.storage_trace:
            self.assertEqual(len(sample), 3, sample)

        self.assertEqual(res.storage_trace_for(0), [(0.0, 1.0), (20.0, 2.0)])
        self.assertEqual(res.storage_trace_for(1), [(10.0, 3.0), (30.0, 6.0)])

    def test_a_full_spacecraft_refusing_work_leaves_a_plateau_not_a_gap(self):
        """Drops are sampled too, so saturation is visible in the history.

        Four 1 GB scenes against 2 GB of storage. The last two are refused,
        and each refusal records the unchanged 2 GB occupancy. Without those
        samples the trace would simply stop and a reader could not tell a
        saturated spacecraft from an idle one.
        """
        plan = [Acquisition(0, 100.0 * i, 1.0) for i in range(4)]
        res = self.run_sim(plan, contacts=[], storage_gb=2.0)

        self.assertEqual(res.dropped, 2)
        self.assertEqual(res.storage_trace_for(0),
                         [(0.0, 1.0), (100.0, 2.0), (200.0, 2.0), (300.0, 2.0)])

    def test_trace_is_time_ordered_and_ends_where_the_data_sits(self):
        """Samples are chronological, and the last one is what is left on board."""
        plan = [Acquisition(0, 0.0, 1.0), Acquisition(0, 10.0, 1.0),
                Acquisition(0, 20.0, 1.0)]
        res = self.run_sim(plan, [self.contact(0, 100.0,
                                               100.0 + SECONDS_PER_GB)])

        times = [t for t, _, _ in res.storage_trace]
        self.assertEqual(times, sorted(times))

        self.assertEqual(res.downlinked, 1)
        self.assertEqual(res.stranded, 2)
        final_occupancy = res.storage_trace_for(0)[-1][1]
        self.assertAlmostEqual(final_occupancy, res.stranded_gb)

    def test_trace_for_a_spacecraft_with_no_data_is_empty(self):
        plan = [Acquisition(0, 0.0, 1.0)]
        res = self.run_sim(plan, contacts=[])

        self.assertEqual(res.storage_trace_for(7), [])


if __name__ == '__main__':
    unittest.main()

"""Behaviour of the downlink queue across a synthetic no-contact interval.

A ground station outage is the case the replay tests do not reach: they check
what happens inside a contact, not what happens when there is no contact for a
long time. An outage is also where a constellation model is easiest to get
quietly wrong, because data that never reaches the ground has to be accounted
for somewhere or it simply disappears from the result.

Every number below is hand-calculable. The station sits at the link model's
reference range, so its rate fraction is exactly 1.0 and the rate is exactly
800 Mbps; a 1 GB scene is 8e9 bits and therefore takes exactly 10 s of
contact. Nothing here depends on orbital geometry.
"""

import unittest

from downlink import GB_TO_BITS, Acquisition, Contact, LinkModel, simulate
from orbits import GroundStation, Pass

RATE_MBPS = 800.0
SCENE_GB = 1.0
SECONDS_PER_SCENE = SCENE_GB * GB_TO_BITS / (RATE_MBPS * 1e6)  # exactly 10 s


class OutageTests(unittest.TestCase):
    def setUp(self):
        self.station = GroundStation('TEST', 0.0, 0.0,
                                     downlink_rate_mbps=RATE_MBPS)
        self.stations = {self.station.name: self.station}
        self.link = LinkModel()

    def contact(self, start, end):
        # min_range_km equal to the link model's reference range pins the rate
        # fraction at 1.0, so the arithmetic below is exact.
        window = Pass(0, self.station.name, start, end, 90.0,
                      self.link.reference_range_km)
        return Contact(window, start, end)

    def plan(self, times):
        return [Acquisition(0, t, SCENE_GB) for t in times]

    def run_sim(self, plan, contacts, storage_gb=100.0):
        return simulate(plan, contacts, self.stations, self.link, storage_gb)

    # -- the ledger ------------------------------------------------------

    def test_scene_ledger_closes_when_a_run_ends_mid_outage(self):
        """Three scenes, one contact big enough for one, then nothing.

        Contact is 10 s, which is exactly one scene. Scene 0 completes at
        t = 310 s for a latency of 310 s. Scenes 1 and 2 are still on board
        when the run ends and must be reported as stranded, not silently
        dropped from the accounting.
        """
        plan = self.plan([0.0, 100.0, 200.0])
        res = self.run_sim(plan, [self.contact(300.0, 300.0 + SECONDS_PER_SCENE)])

        self.assertEqual(res.acquired, 3)
        self.assertEqual(res.downlinked, 1)
        self.assertEqual(res.dropped, 0)
        self.assertEqual(res.stranded, 2)
        self.assertEqual(res.latencies_s, [310.0])
        self.assertAlmostEqual(res.downlinked_gb, 1.0)
        self.assertAlmostEqual(res.stranded_gb, 2.0)

        # Every acquisition ends up in exactly one of three states.
        self.assertEqual(res.acquired, res.downlinked + res.dropped + res.stranded)
        self.assertAlmostEqual(res.acquired * SCENE_GB,
                               res.downlinked_gb + res.stranded_gb)

    def test_partial_transfer_is_stranded_in_full(self):
        """Half a scene on the ground is not half a delivered product.

        The contact is 5 s, which moves half of scene 0. Nothing completes,
        so the scene counts as stranded at its full size and the bits already
        sent are charged to nobody. This keeps the GB ledger closed.
        """
        plan = self.plan([0.0])
        res = self.run_sim(plan, [self.contact(100.0, 105.0)])

        self.assertEqual(res.downlinked, 0)
        self.assertEqual(res.stranded, 1)
        self.assertAlmostEqual(res.downlinked_gb, 0.0)
        self.assertAlmostEqual(res.stranded_gb, SCENE_GB)
        self.assertEqual(res.latencies_s, [])

    # -- behaviour across the gap ---------------------------------------

    def test_nothing_is_delivered_inside_a_no_contact_interval(self):
        """Ten scenes, a short contact, a long outage, then a long contact.

        The first contact is 20 s and clears scenes 0 and 1. The outage runs
        from t = 270 s to t = 2000 s. The remaining eight scenes can only
        leave during the second contact, so no delivery may be timestamped
        inside the gap, and the last scene acquired before the outage must
        wait at least until the gap ends.
        """
        acquisition_times = [100.0 * i for i in range(10)]
        plan = self.plan(acquisition_times)
        gap_start, gap_end = 270.0, 2000.0
        contacts = [
            self.contact(250.0, 250.0 + 2 * SECONDS_PER_SCENE),  # 2 scenes
            self.contact(gap_end, gap_end + 20 * SECONDS_PER_SCENE),
        ]
        res = self.run_sim(plan, contacts)

        self.assertEqual(res.downlinked, 10)
        self.assertEqual(res.stranded, 0)
        self.assertEqual(res.dropped, 0)

        # The queue is FIFO and these scenes all belong to one satellite, so
        # latencies come back in acquisition order and pair up positionally.
        # That ordering is a contract of the model, so assert on it directly
        # rather than sorting and losing the correspondence.
        delivered_at = [t + lat for t, lat
                        in zip(acquisition_times, res.latencies_s)]
        self.assertEqual(len(delivered_at), len(acquisition_times))

        in_gap = [d for d in delivered_at if gap_start < d < gap_end]
        self.assertEqual(in_gap, [],
                         f'deliveries inside the outage: {in_gap}')

        # Two scenes left before the outage, at 260 s and 270 s.
        self.assertEqual(delivered_at[:2], [260.0, 270.0])
        # The other eight waited it out and left in the contact after it.
        self.assertTrue(all(d >= gap_end for d in delivered_at[2:]),
                        delivered_at[2:])

    def test_backlog_during_an_outage_is_bounded_by_storage(self):
        """With no contacts at all, storage sets how much survives.

        Twelve scenes of 1 GB arrive against 5 GB of storage and there is
        never a contact. Five scenes fit, the other seven are refused at the
        door, and nothing is delivered. The run is pure backlog, which makes
        it the clearest statement of what the drop rule actually does.
        """
        plan = self.plan([100.0 * i for i in range(12)])
        res = self.run_sim(plan, contacts=[], storage_gb=5.0)

        self.assertEqual(res.acquired, 12)
        self.assertEqual(res.downlinked, 0)
        self.assertEqual(res.stranded, 5)
        self.assertEqual(res.dropped, 7)
        self.assertAlmostEqual(res.peak_storage_gb, 5.0)
        self.assertEqual(res.acquired, res.downlinked + res.dropped + res.stranded)

    def test_percentiles_describe_delivered_scenes_only(self):
        """A reported latency is conditioned on the scene arriving at all.

        One scene gets down, one is stranded by the outage. The median
        latency is the delivered scene's, and says nothing about the one
        still on board. Comparing two configurations on latency alone is
        therefore only fair when their drop and strand counts match.
        """
        plan = self.plan([0.0, 100.0])
        res = self.run_sim(plan, [self.contact(200.0, 200.0 + SECONDS_PER_SCENE)])

        self.assertEqual(res.downlinked, 1)
        self.assertEqual(res.stranded, 1)
        self.assertEqual(res.percentile(0.5), 210.0)
        self.assertEqual(len(res.latencies_s), res.downlinked)

    def test_contact_with_an_empty_queue_consumes_no_data(self):
        """A pass over an idle satellite still books contact time."""
        res = self.run_sim([], [self.contact(0.0, 600.0)])

        self.assertEqual(res.acquired, 0)
        self.assertEqual(res.downlinked, 0)
        self.assertEqual(res.stranded, 0)
        self.assertAlmostEqual(res.contact_seconds, 600.0)

    def test_replay_after_an_outage_is_deterministic(self):
        """The stranded path must not leak state between runs either."""
        plan = self.plan([0.0, 100.0, 200.0])
        contacts = [self.contact(300.0, 300.0 + SECONDS_PER_SCENE)]
        first = self.run_sim(plan, contacts)
        second = self.run_sim(plan, contacts)

        self.assertEqual(first.latencies_s, second.latencies_s)
        self.assertEqual(first.stranded, second.stranded)
        self.assertAlmostEqual(first.stranded_gb, second.stranded_gb)


if __name__ == '__main__':
    unittest.main()

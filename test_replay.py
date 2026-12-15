"""Deterministic checks for replaying a synthetic image delivery plan."""

import math
import unittest

from downlink import Acquisition, Contact, LinkModel, simulate
from orbits import GroundStation, Pass


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.station = GroundStation('TEST', 0.0, 0.0, downlink_rate_mbps=800.0)
        self.plan = [Acquisition(satellite=0, time_s=0.0, size_gb=1.0)]

    def contact(self, start, end):
        window = Pass(0, self.station.name, start, end, 90.0, 550.0)
        return Contact(window, start, end)

    def replay(self, contacts):
        return simulate(self.plan, contacts, {self.station.name: self.station},
                        LinkModel(), storage_gb=2.0)

    def test_identical_replays_match_hand_calculation(self):
        contacts = [self.contact(20.0, 35.0)]
        first = self.replay(contacts)
        second = self.replay(contacts)
        self.assertEqual(first.latencies_s, [30.0])
        self.assertEqual(second.latencies_s, first.latencies_s)
        self.assertEqual(self.plan[0].bits_remaining, 8e9)
        self.assertIsNone(self.plan[0].downlinked_at)

    def test_partial_transfer_stays_within_its_own_run(self):
        short_pass = self.contact(20.0, 25.0)
        partial = self.replay([short_pass])
        self.assertEqual(partial.downlinked, 0)
        self.assertTrue(math.isnan(partial.percentile(0.5)))
        resumed = self.replay([short_pass, self.contact(40.0, 50.0)])
        self.assertEqual(resumed.latencies_s, [45.0])
        self.assertEqual(resumed.downlinked_gb, 1.0)


if __name__ == '__main__':
    unittest.main()

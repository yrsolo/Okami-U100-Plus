from pathlib import Path
import tempfile
import unittest

from okami_control.charging import ChargingEstimate


def telemetry(level, state='PileCharging'):
    return {'available': True, 'initialized': True, 'work_status': state, 'battery_percent': level}


class ChargingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / 'charging.sqlite3'
        self.charging = ChargingEstimate(self.path)

    def tearDown(self):
        self.charging.close()
        self.directory.cleanup()

    def collect(self):
        for minute in range(11):
            self.charging.observe(telemetry(50 + minute//5), 1000 + 60*minute)

    def test_waits_for_real_increase_then_estimates(self):
        self.charging.observe(telemetry(50), 1000)
        self.assertEqual(self.charging.estimate(telemetry(50), 1000), {'status':'collecting'})
        self.collect()
        estimate=self.charging.estimate(telemetry(52), 1600)
        self.assertEqual(estimate['status'], 'estimated')
        self.assertEqual(estimate['seconds_remaining'], 48*300)
        self.assertEqual(estimate['gained_percent'], 2)

    def test_estimate_persists_through_short_restart(self):
        self.collect()
        self.charging.close()
        self.charging=ChargingEstimate(self.path)
        self.charging.observe(telemetry(52), 1650)
        self.assertEqual(self.charging.estimate(telemetry(52),1650)['status'],'estimated')

    def test_long_connection_gap_starts_new_measurement(self):
        self.collect()
        self.charging.observe(telemetry(53), 1900)
        self.assertEqual(self.charging.estimate(telemetry(53), 1900), {'status':'collecting'})

    def test_leaving_dock_and_decreasing_charge_reset_measurement(self):
        self.collect()
        self.charging.observe(telemetry(52,'AutoClean'),1610)
        self.assertIsNone(self.charging.estimate(telemetry(52,'AutoClean'),1610))
        self.charging.observe(telemetry(51),1620)
        self.assertEqual(self.charging.estimate(telemetry(51),1620),{'status':'collecting'})
        self.charging.observe(telemetry(50),1680)
        self.assertEqual(len(self.charging.samples),1)

    def test_missing_snapshot_does_not_erase_and_stale_is_not_used(self):
        self.collect()
        self.charging.observe({'available':False},1610)
        self.assertEqual(self.charging.estimate(telemetry(52),1610)['status'],'estimated')
        self.assertEqual(self.charging.estimate(telemetry(52),1800),{'status':'collecting'})

    def test_full_and_noncharging(self):
        self.assertEqual(self.charging.estimate(telemetry(100),1000),{'status':'full'})
        self.assertIsNone(self.charging.estimate(telemetry(100,'Pause'),1000))


if __name__=='__main__':
    unittest.main()

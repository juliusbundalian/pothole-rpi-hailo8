import unittest

from pothole_runtime.gps import (
    FixedTestLocationProvider,
    GpsFix,
    GpsFixBuffer,
    parse_gga,
    parse_rmc,
)


class GpsTests(unittest.TestCase):
    def test_parse_neo_m8n_gga_fix(self):
        fix = parse_gga("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47", 12.5)
        self.assertEqual(round(fix.latitude, 6), 48.1173)
        self.assertEqual(round(fix.longitude, 6), 11.516667)
        self.assertEqual(fix.quality, 1)
        self.assertEqual(fix.satellite_count, 8)
        self.assertEqual(fix.hdop, 0.9)

    def test_parse_rmc_includes_receiver_time_speed_and_heading(self):
        fix = parse_rmc("$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A", 4.0)
        self.assertEqual(fix.receiver_time.isoformat(), "1994-03-23T12:35:19+00:00")
        self.assertEqual(round(fix.speed_mps, 4), 11.5235)
        self.assertEqual(fix.heading_deg, 84.4)

    def test_fix_buffer_selects_closest_valid_fix_within_age(self):
        fixes = GpsFixBuffer(capacity=2)
        fixes.add(GpsFix(14.6, 121.0, 10.0, quality=1))
        fixes.add(GpsFix(14.7, 121.1, 12.0, quality=1))
        fixes.add(GpsFix(0.0, 0.0, 13.0, quality=0))
        self.assertEqual(fixes.closest(11.7).latitude, 14.7)
        self.assertIsNone(fixes.closest(20.0))

    def test_checksum_and_invalid_coordinates_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "checksum"):
            parse_gga("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*00", 0.0)

    def test_fixed_test_locations_advance_in_road_order_and_wrap(self):
        locations = FixedTestLocationProvider()
        expected = [
            (14.1007621, 122.9548663),
            (14.0992907, 122.9523167),
            (14.0978566, 122.9500561),
            (14.0962851, 122.9478188),
            (14.0943860, 122.9453363),
            (14.0922712, 122.9429337),
            (14.0904754, 122.9411534),
            (14.0886116, 122.9392736),
            (14.0862484, 122.9369127),
            (14.0843759, 122.9348591),
        ]

        fixes = [locations.closest(float(index)) for index in range(11)]

        self.assertEqual(
            [(fix.latitude, fix.longitude) for fix in fixes[:10]], expected
        )
        self.assertEqual(
            (fixes[10].latitude, fixes[10].longitude), expected[0]
        )
        self.assertTrue(all(fix.quality == 6 for fix in fixes))
        self.assertTrue(all(fix.accuracy_m == 10.0 for fix in fixes))
        self.assertTrue(all(fix.satellite_count is None for fix in fixes))
        self.assertTrue(all(fix.hdop is None for fix in fixes))


if __name__ == "__main__":
    unittest.main()

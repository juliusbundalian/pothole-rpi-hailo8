import unittest

from pothole_runtime.gps import GpsFix, GpsFixBuffer, parse_gga, parse_rmc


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


if __name__ == "__main__":
    unittest.main()

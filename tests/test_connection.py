import unittest

from pothole_runtime.connection import ApiConnectionConfig


class ConnectionConfigTests(unittest.TestCase):
    def test_production_requires_https_and_redacts_key(self):
        values = {
            "ROADWATCH_ENVIRONMENT": "production",
            "ROADWATCH_API_URL": "https://api.roadwatch.example",
            "ROADWATCH_DEVICE_API_KEY": "example-device-key",
            "ROADWATCH_STATE_DIR": "/var/lib/roadwatch",
        }
        config = ApiConnectionConfig.from_environment(values)
        self.assertEqual(config.environment, "production")
        self.assertNotIn(values["ROADWATCH_DEVICE_API_KEY"], repr(config))

        values["ROADWATCH_API_URL"] = "http://api.roadwatch.example"
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            ApiConnectionConfig.from_environment(values)

    def test_development_allows_loopback_http(self):
        config = ApiConnectionConfig.from_environment({
            "ROADWATCH_ENVIRONMENT": "development",
            "ROADWATCH_API_URL": "http://127.0.0.1:8000",
            "ROADWATCH_DEVICE_API_KEY": "test-key",
            "ROADWATCH_STATE_DIR": "roadwatch_state",
        })
        self.assertEqual(config.api_url, "http://127.0.0.1:8000")

    def test_invalid_environment_or_url_components_are_rejected(self):
        base = {
            "ROADWATCH_ENVIRONMENT": "development",
            "ROADWATCH_API_URL": "https://api.roadwatch.example",
            "ROADWATCH_DEVICE_API_KEY": "test-key",
        }
        invalid_values = (
            ("ROADWATCH_ENVIRONMENT", "test"),
            ("ROADWATCH_API_URL", "ftp://api.roadwatch.example"),
            ("ROADWATCH_API_URL", "https://key@api.roadwatch.example"),
            ("ROADWATCH_API_URL", "https://api.roadwatch.example?debug=true"),
            ("ROADWATCH_API_URL", "https://api.roadwatch.example#status"),
            ("ROADWATCH_DEVICE_API_KEY", "   "),
        )
        for name, value in invalid_values:
            with self.subTest(name=name, value=value):
                values = {**base, name: value}
                with self.assertRaises(ValueError):
                    ApiConnectionConfig.from_environment(values)

    def test_malformed_unicode_url_error_does_not_disclose_credentials(self):
        secret = "example-device-key"
        values = {
            "ROADWATCH_ENVIRONMENT": "production",
            "ROADWATCH_API_URL": f"https://{secret}@api\uff0froadwatch.example",
            "ROADWATCH_DEVICE_API_KEY": "registered-key",
        }

        with self.assertRaises(ValueError) as raised:
            ApiConnectionConfig.from_environment(values)

        self.assertEqual(str(raised.exception), "ROADWATCH_API_URL is invalid")
        self.assertNotIn(secret, str(raised.exception))

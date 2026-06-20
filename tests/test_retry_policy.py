import unittest

from mavuno_import_api.retry_policy import is_retryable_error, retry_delay_seconds


class RetryPolicyTests(unittest.TestCase):
    def test_classifies_transient_network_errors_as_retryable(self):
        self.assertTrue(is_retryable_error("<urlopen error [Errno 104] Connection reset by peer>"))
        self.assertTrue(is_retryable_error("<urlopen error [Errno 99] Cannot assign requested address>"))
        self.assertTrue(is_retryable_error("HTTP Error 503: Service Unavailable"))
        self.assertTrue(is_retryable_error("Temporary failure in name resolution"))

    def test_does_not_retry_business_validation_errors(self):
        self.assertFalse(is_retryable_error("Location match not found for zone: Jima"))
        self.assertFalse(is_retryable_error("Missing required phone type."))
        self.assertFalse(is_retryable_error("HTTP Error 404: Not Found"))

    def test_retry_delay_uses_capped_backoff(self):
        self.assertEqual(retry_delay_seconds(retry_count=1, base_seconds=30, max_seconds=300), 30)
        self.assertEqual(retry_delay_seconds(retry_count=2, base_seconds=30, max_seconds=300), 60)
        self.assertEqual(retry_delay_seconds(retry_count=5, base_seconds=30, max_seconds=300), 300)


if __name__ == "__main__":
    unittest.main()

import importlib.util
import json
import pathlib
import unittest


MODULE_PATH = pathlib.Path(__file__).parents[1] / "ses-email-events" / "ses_email_event_logger.py"
SPEC = importlib.util.spec_from_file_location("ses_email_event_logger", MODULE_PATH)
ses_email_event_logger = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ses_email_event_logger)


def sns_record(payload):
    return {"Sns": {"Message": json.dumps(payload)}}


class SesEmailEventLoggerTest(unittest.TestCase):
    def test_delivery_event_logs_message_and_user_ids_without_recipient_pii(self):
        recipient = "private.person@example.com"
        payload = {
            "eventType": "Delivery",
            "mail": {
                "messageId": "ses-message-123",
                "timestamp": "2026-12-04T01:03:51.000Z",
                "destination": [recipient],
                "tags": {
                    "purpose": ["password-reset"],
                    "roadmap_user_id": ["1174"],
                },
            },
            "delivery": {"smtpResponse": "250 2.0.0 accepted by receiver"},
        }

        with self.assertLogs(ses_email_event_logger.logger, level="INFO") as captured:
            result = ses_email_event_logger.handler({"Records": [sns_record(payload)]}, None)

        self.assertEqual({"loggedEvents": 1}, result)
        log_line = captured.output[0]
        self.assertIn('"eventType":"Delivery"', log_line)
        self.assertIn('"messageId":"ses-message-123"', log_line)
        self.assertIn('"userId":"1174"', log_line)
        self.assertIn('"smtpStatusCode":"250"', log_line)
        self.assertNotIn(recipient, log_line)
        self.assertNotIn("accepted by receiver", log_line)

    def test_bounce_event_logs_classification_without_recipient_or_diagnostic_text(self):
        recipient = "private.person@example.com"
        payload = {
            "notificationType": "Bounce",
            "mail": {
                "messageId": "ses-message-456",
                "destination": [recipient],
                "tags": {"purpose": ["password-reset"], "roadmap_user_id": ["1174"]},
            },
            "bounce": {
                "bounceType": "Permanent",
                "bounceSubType": "MailboxDoesNotExist",
                "bouncedRecipients": [{"emailAddress": recipient, "diagnosticCode": "recipient-specific detail"}],
            },
        }

        with self.assertLogs(ses_email_event_logger.logger, level="INFO") as captured:
            result = ses_email_event_logger.handler({"Records": [sns_record(payload)]}, None)

        self.assertEqual({"loggedEvents": 1}, result)
        self.assertIn('"bounceType":"Permanent"', captured.output[0])
        self.assertNotIn(recipient, captured.output[0])
        self.assertNotIn("recipient-specific detail", captured.output[0])

    def test_unrelated_email_and_malformed_event_are_not_logged_with_payload(self):
        unrelated = {
            "eventType": "Delivery",
            "mail": {
                "destination": ["private.person@example.com"],
                "tags": {"purpose": ["campaign"]},
            },
        }

        with self.assertLogs(ses_email_event_logger.logger, level="WARNING") as captured:
            result = ses_email_event_logger.handler(
                {"Records": [sns_record(unrelated), {"Sns": {"Message": "not-json"}}]}, None)

        self.assertEqual({"loggedEvents": 0}, result)
        self.assertEqual(1, len(captured.output))
        self.assertNotIn("private.person@example.com", captured.output[0])
        self.assertIn("Ignored malformed SES SNS notification", captured.output[0])


if __name__ == "__main__":
    unittest.main()

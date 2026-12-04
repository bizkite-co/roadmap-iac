"""Emit privacy-minimized SES reset-email delivery events to CloudWatch Logs."""

import json
import logging
import re

logger = logging.getLogger()
logger.setLevel(logging.INFO)

USER_ID = re.compile(r"\d{1,12}\Z")
SMTP_CODE = re.compile(r"\b([245]\d\d)\b")


def _tag_value(tags, name):
    value = tags.get(name)
    if isinstance(value, list):
        return value[0] if value else None
    return value if isinstance(value, str) else None


def _event_record(payload):
    mail = payload.get("mail") or {}
    tags = mail.get("tags") or {}
    if _tag_value(tags, "purpose") != "password-reset":
        return None

    raw_user_id = _tag_value(tags, "roadmap_user_id")
    user_id = raw_user_id if raw_user_id and USER_ID.fullmatch(raw_user_id) else None
    event_type = payload.get("eventType") or payload.get("notificationType") or "Unknown"
    if not re.fullmatch(r"[A-Za-z]{1,40}", str(event_type)):
        event_type = "Unknown"

    result = {
        "event": "ses-password-reset",
        "eventType": event_type,
        "messageId": mail.get("messageId"),
        "timestamp": mail.get("timestamp"),
        "userId": user_id,
        "recipientCount": len(mail.get("destination") or []),
    }

    event_details = payload.get(str(event_type)[0].lower() + str(event_type)[1:]) or {}
    if event_type == "Bounce":
        result["bounceType"] = event_details.get("bounceType")
        result["bounceSubType"] = event_details.get("bounceSubType")
    elif event_type == "Complaint":
        result["complaintFeedbackType"] = event_details.get("complaintFeedbackType")
    elif event_type == "DeliveryDelay":
        result["delayType"] = event_details.get("delayType")
    elif event_type == "Delivery":
        response = event_details.get("smtpResponse", "")
        match = SMTP_CODE.search(response) if isinstance(response, str) else None
        result["smtpStatusCode"] = match.group(1) if match else None

    return result


def handler(event, _context):
    logged = 0
    for record in event.get("Records", []):
        try:
            payload = json.loads(record["Sns"]["Message"])
        except (KeyError, TypeError, json.JSONDecodeError):
            logger.warning("Ignored malformed SES SNS notification")
            continue

        summary = _event_record(payload)
        if summary is None:
            continue
        logger.info(json.dumps(summary, separators=(",", ":"), sort_keys=True))
        logged += 1

    return {"loggedEvents": logged}

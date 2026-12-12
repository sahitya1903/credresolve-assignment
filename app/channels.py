"""Outbound channel adapters.

Per the assignment rules we never message real people: WhatsApp / SMS / email to leads are written
to the `outbox` table ("simulated_sent") and mirrored into the lead's conversation so the customer
simulator shows them. In production each adapter is a thin client (WhatsApp Cloud API, an SMS
gateway, SES/SendGrid) behind the same send() signature.

Management reports *can* be delivered for real via SMTP or a Slack webhook if configured.
Consent is re-checked at send time - never only at scheduling time.
"""
from __future__ import annotations

import json
import smtplib
import urllib.request
from email.message import EmailMessage

from . import clock, db, leads
from .config import settings


def _conversation_for(lead_id: str, channel: str) -> int:
    conv = db.query_one("SELECT id FROM conversations WHERE lead_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                        [lead_id])
    if conv:
        return conv["id"]
    return db.insert("conversations", {"lead_id": lead_id, "channel": channel,
                                       "started_at": clock.now_iso(), "last_message_at": clock.now_iso()})


def send_to_lead(lead_id: str, channel: str, body: str, kind: str = "followup", subject: str | None = None,
                 meta: dict | None = None) -> dict:
    lead = db.get_lead(lead_id)
    ok, why = leads.channel_allowed(lead, channel)
    to_addr = lead.get("email") if channel == "email" else lead.get("phone")
    if not ok:
        db.insert("outbox", {"lead_id": lead_id, "channel": channel, "to_addr": to_addr, "subject": subject,
                             "body": body, "kind": kind, "status": f"blocked: {why}", "created_at": clock.now_iso()})
        db.log_event(lead_id, "send_blocked", {"channel": channel, "reason": why, "kind": kind})
        return {"sent": False, "reason": why}
    db.insert("outbox", {"lead_id": lead_id, "channel": channel, "to_addr": to_addr, "subject": subject,
                         "body": body, "kind": kind, "status": "simulated_sent", "created_at": clock.now_iso()})
    conv_id = _conversation_for(lead_id, channel)
    db.insert("messages", {"conversation_id": conv_id, "lead_id": lead_id, "role": "agent", "channel": channel,
                           "content": body, "created_at": clock.now_iso(),
                           "meta_json": json.dumps({"outbound": True, "kind": kind, **(meta or {})})})
    db.update("conversations", "id", conv_id, {"last_message_at": clock.now_iso()})
    db.update_lead(lead_id, {"last_contact_at": clock.now_iso()})
    leads.advance_stage(lead_id, "contacted", f"outbound {kind} via {channel}")
    db.log_event(lead_id, "outbound_sent", {"channel": channel, "kind": kind})
    return {"sent": True, "channel": channel, "conversation_id": conv_id}


def deliver_report(subject: str, markdown: str, html: str) -> list[str]:
    """Deliver the management report: outbox always, plus real SMTP / Slack when configured."""
    delivered = []
    for addr in settings.management_emails:
        db.insert("outbox", {"lead_id": None, "channel": "email", "to_addr": addr, "subject": subject,
                             "body": markdown, "kind": "management_report", "status": "simulated_sent",
                             "created_at": clock.now_iso()})
        delivered.append(f"outbox:{addr}")
    if settings.smtp_host and settings.smtp_user:
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, settings.smtp_user, ", ".join(settings.management_emails)
            msg.set_content(markdown)
            msg.add_alternative(html, subtype="html")
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
                s.starttls()
                s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
            delivered.append("smtp")
        except Exception as e:  # delivery failure must not lose the report - it is stored on disk/DB
            db.log_event(None, "report_delivery_failed", {"channel": "smtp", "error": str(e)})
    if settings.slack_webhook_url:
        try:
            payload = json.dumps({"text": f"*{subject}*\n" + markdown[:3500]}).encode()
            req = urllib.request.Request(settings.slack_webhook_url, data=payload,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10)
            delivered.append("slack")
        except Exception as e:
            db.log_event(None, "report_delivery_failed", {"channel": "slack", "error": str(e)})
    return delivered

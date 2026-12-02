import asyncio
import logging
from datetime import datetime
from typing import Optional

import resend
from app.core.config import settings

logger = logging.getLogger(__name__)
resend.api_key = settings.RESEND_API_KEY


class EmailService:
    """Asynchronous wrapper around Resend for APQP alerts and upline escalations."""

    @staticmethod
    def _send_sync(params: dict) -> Optional[dict]:
        if not settings.RESEND_API_KEY or settings.RESEND_API_KEY.startswith("re_your_"):
            logger.warning(
                "RESEND_API_KEY is not configured with a live key. Skipping external send to %s",
                params.get("to"),
            )
            return None
        return resend.Emails.send(params)

    @classmethod
    async def send_upline_password_reset_alert(
        cls,
        manager_email: str,
        manager_name: str,
        subordinate_name: str,
        subordinate_emp_id: str,
        subordinate_email: str,
        plant_location: str,
        requested_at: datetime,
        reason: Optional[str] = None,
    ) -> None:
        """
        Notifies the user's upline manager (or fallback plant admin) that a subordinate
        has requested a direct password reset via the Admin User Management portal.
        """
        formatted_time = requested_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        reason_block = (
            f"<p><strong>User Note:</strong> {reason}</p>"
            if reason
            else ""
        )

        html_body = f"""
        <div style="font-family: Arial, sans-serif; color: #1f2937; max-width: 600px;">
            <h2 style="color: #0056b3; border-bottom: 2px solid #0056b3; padding-bottom: 8px;">
                Uno Minda APQP — Password Reset Request
            </h2>
            <p>Hello <strong>{manager_name}</strong>,</p>
            <p>A team member reporting to you has requested an administrative password reset:</p>
            <table style="width: 100%; border-collapse: collapse; margin: 16px 0;">
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Employee Name</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{subordinate_name}</td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Employee ID</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{subordinate_emp_id}</td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Email</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{subordinate_email}</td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Plant</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{plant_location}</td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Requested At</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{formatted_time}</td>
                </tr>
            </table>
            {reason_block}
            <p>
                Please log into the <strong>Admin &gt; User Hierarchy</strong> dashboard to issue a temporary
                password. The user will be required to set a new personal password immediately upon login.
            </p>
        </div>
        """

        params = {
            "from": settings.EMAIL_FROM,
            "to": [manager_email],
            "subject": f"[Action Required] Password Reset Request: {subordinate_name} ({subordinate_emp_id})",
            "html": html_body,
        }

        try:
            await asyncio.to_thread(cls._send_sync, params)
        except Exception as exc:
            logger.error(
                "Failed to dispatch password reset alert via Resend to %s: %s",
                manager_email,
                exc,
            )

    @classmethod
    async def send_observation_assigned_alert(
        cls,
        assignee_email: str,
        assignee_name: str,
        ticket_number: str,
        project_code: str,
        customer_name: str,
        model_name: str,
        plant_location: str,
        sop_code: str,
        item_code: str,
        issue_description: str,
        target_date: str,
        raised_by_name: str,
    ) -> None:
        """
        Dispatches an email via Resend when a Quality Checksheet observation ticket
        is assigned to an engineer or CFT owner.
        """
        html_body = f"""
        <div style="font-family: Arial, sans-serif; color: #1f2937; max-width: 620px;">
            <h2 style="color: #b91c1c; border-bottom: 2px solid #b91c1c; padding-bottom: 8px;">
                Uno Minda APQP — New Checksheet Observation Assigned
            </h2>
            <p>Hello <strong>{assignee_name}</strong>,</p>
            <p>
                An open observation (<strong>{ticket_number}</strong>) was logged by
                <strong>{raised_by_name}</strong> during stage-gate review and requires your corrective action:
            </p>
            <table style="width: 100%; border-collapse: collapse; margin: 16px 0;">
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Ticket No.</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;"><strong>{ticket_number}</strong></td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Program / Plant</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{project_code} — {customer_name} {model_name} ({plant_location})</td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Checksheet / Item</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{sop_code} (Item #{item_code})</td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Target Closure Date</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db; color: #b91c1c;"><strong>{target_date}</strong></td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #d1d5db; background: #f9fafb;"><strong>Observation Details</strong></td>
                    <td style="padding: 8px; border: 1px solid #d1d5db;">{issue_description}</td>
                </tr>
            </table>
            <p>
                Please submit your corrective action plan and verification evidence in the
                <strong>APQP Observations</strong> module before the target date to avoid Gate lock delays.
            </p>
        </div>
        """

        params = {
            "from": settings.EMAIL_FROM,
            "to": [assignee_email],
            "subject": f"[{ticket_number}] Action Required: {project_code} ({sop_code} #{item_code}) — Due {target_date}",
            "html": html_body,
        }

        try:
            await asyncio.to_thread(cls._send_sync, params)
        except Exception as exc:
            logger.error(
                "Failed to dispatch observation alert via Resend to %s: %s",
                assignee_email,
                exc,
            )

    @classmethod
    async def send_overdue_escalation_alert(
        cls,
        recipient_email: str,
        recipient_name: str,
        cc_email: Optional[str],
        overdue_observations: list[dict],
        delayed_activities: list[dict],
        as_of_date: str,
    ) -> None:
        """
        Sends a consolidated daily SLA-breach digest via Resend for newly overdue
        checksheet observations and delayed DMP activities.
        """
        if not overdue_observations and not delayed_activities:
            return

        obs_rows_html = ""
        for item in overdue_observations:
            obs_rows_html += f"""
            <tr>
                <td style="padding: 8px; border: 1px solid #d1d5db;"><strong>{item['ticket_number']}</strong></td>
                <td style="padding: 8px; border: 1px solid #d1d5db;">{item['project_code']} ({item['plant_location']})</td>
                <td style="padding: 8px; border: 1px solid #d1d5db;">{item['sop_code']} #{item['item_code']}</td>
                <td style="padding: 8px; border: 1px solid #d1d5db; color: #b91c1c;"><strong>{item['target_date']}</strong></td>
                <td style="padding: 8px; border: 1px solid #d1d5db;">{item['issue_description']}</td>
            </tr>
            """

        dmp_rows_html = ""
        for act in delayed_activities:
            dmp_rows_html += f"""
            <tr>
                <td style="padding: 8px; border: 1px solid #d1d5db;">{act['project_code']} ({act['plant_location']})</td>
                <td style="padding: 8px; border: 1px solid #d1d5db;">Gate {act['gate_number']}</td>
                <td style="padding: 8px; border: 1px solid #d1d5db;">{act['activity_name']}</td>
                <td style="padding: 8px; border: 1px solid #d1d5db; color: #b91c1c;"><strong>{act['plan_end_date']}</strong></td>
            </tr>
            """

        obs_section = (
            f"""
            <h3 style="color: #b91c1c; margin-top: 20px;">Overdue Quality Checksheet Observations ({len(overdue_observations)})</h3>
            <table style="width: 100%; border-collapse: collapse; font-size: 13px;">
                <tr style="background: #fef2f2;">
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">Ticket</th>
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">Project</th>
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">SOP Item</th>
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">Target Date</th>
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">Issue</th>
                </tr>
                {obs_rows_html}
            </table>
            """
            if overdue_observations
            else ""
        )

        dmp_section = (
            f"""
            <h3 style="color: #b45309; margin-top: 20px;">Delayed DMP Schedule Activities ({len(delayed_activities)})</h3>
            <table style="width: 100%; border-collapse: collapse; font-size: 13px;">
                <tr style="background: #fffbeb;">
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">Project</th>
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">Gate</th>
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">DMP Activity</th>
                    <th style="padding: 8px; border: 1px solid #d1d5db; text-align: left;">Plan End Date</th>
                </tr>
                {dmp_rows_html}
            </table>
            """
            if delayed_activities
            else ""
        )

        html_body = f"""
        <div style="font-family: Arial, sans-serif; color: #1f2937; max-width: 720px;">
            <h2 style="color: #b91c1c; border-bottom: 2px solid #b91c1c; padding-bottom: 8px;">
                Uno Minda APQP — Daily SLA Overdue Escalation ({as_of_date})
            </h2>
            <p>Hello <strong>{recipient_name}</strong>,</p>
            <p>
                The nightly APQP compliance scan has flagged the following items past their target completion date.
                Active Gate transitions remain locked until these items are resolved:
            </p>
            {obs_section}
            {dmp_section}
            <p style="margin-top: 20px;">
                Please update your DMP actual dates or submit corrective action evidence in the
                <strong>Uno Minda APQP Portal</strong> immediately.
            </p>
        </div>
        """

        params: dict = {
            "from": settings.EMAIL_FROM,
            "to": [recipient_email],
            "subject": f"[APQP SLA Alert] {len(overdue_observations)} Overdue Observation(s), {len(delayed_activities)} Delayed Activity(s) — {as_of_date}",
            "html": html_body,
        }
        if cc_email and cc_email.lower() != recipient_email.lower():
            params["cc"] = [cc_email]

        try:
            await asyncio.to_thread(cls._send_sync, params)
        except Exception as exc:
            logger.error(
                "Failed to dispatch overdue escalation email to %s: %s",
                recipient_email,
                exc,
            )

    @classmethod
    async def send_dmp_plan_submitted_alert(
        cls,
        recipient_email: str,
        recipient_name: str,
        submitted_by_name: str,
        project_code: str,
        customer_name: str,
        model_name: str,
        plant_location: str,
    ) -> None:
        html_body = f"""
        <div style="font-family: Arial, sans-serif; color: #1f2937; max-width: 600px;">
            <h2 style="color: #0056b3; border-bottom: 2px solid #0056b3; padding-bottom: 8px;">
                Uno Minda APQP — Planned DMP Submitted for Baseline Approval
            </h2>
            <p>Hello <strong>{recipient_name}</strong>,</p>
            <p>
                <strong>{submitted_by_name}</strong> has completed the planned Design Micro Plan (DMP) for
                <strong>{project_code} — {customer_name} {model_name} ({plant_location})</strong>
                and submitted it for your final Super Admin baseline approval.
            </p>
            <p>
                Once approved, the planned baseline will be locked and protected, and execution will open for the assigned engineer.
            </p>
        </div>
        """
        params = {
            "from": settings.EMAIL_FROM,
            "to": [recipient_email],
            "subject": f"[DMP Plan Approval] {project_code} — {customer_name} {model_name} ({plant_location})",
            "html": html_body,
        }
        try:
            await asyncio.to_thread(cls._send_sync, params)
        except Exception as exc:
            logger.error("Failed to dispatch DMP plan approval email: %s", exc)

    @classmethod
    async def send_gate_submitted_for_upline_alert(
        cls,
        upline_email: str,
        upline_name: str,
        engineer_name: str,
        project_code: str,
        customer_name: str,
        model_name: str,
        gate_number: int,
        gate_name: str,
    ) -> None:
        html_body = f"""
        <div style="font-family: Arial, sans-serif; color: #1f2937; max-width: 600px;">
            <h2 style="color: #0056b3; border-bottom: 2px solid #0056b3; padding-bottom: 8px;">
                Uno Minda APQP — Gate {gate_number} ({gate_name}) Submitted for Upline Approval
            </h2>
            <p>Hello <strong>{upline_name}</strong>,</p>
            <p>
                <strong>{engineer_name}</strong> has completed 100% of Gate {gate_number} ({gate_name}) DMP execution for
                <strong>{project_code} — {customer_name} {model_name}</strong> and submitted it for upline verification and sign-off.
            </p>
            <p>
                Please review the Gate {gate_number} readiness and apply your digital signature to unlock Gate {gate_number + 1 if gate_number < 4 else 'Final Release'}.
            </p>
        </div>
        """
        params = {
            "from": settings.EMAIL_FROM,
            "to": [upline_email],
            "subject": f"[Gate {gate_number} Approval] {project_code} ({gate_name}) — Submitted by {engineer_name}",
            "html": html_body,
        }
        try:
            await asyncio.to_thread(cls._send_sync, params)
        except Exception as exc:
            logger.error("Failed to dispatch gate upline approval email: %s", exc)
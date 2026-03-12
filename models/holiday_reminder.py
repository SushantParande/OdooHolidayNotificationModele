# hr_public_holiday_reminder/models/holiday_reminder.py
from datetime import datetime, timedelta, time as pytime
from pytz import timezone, UTC

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = "res.company"

    ph_reminder_active = fields.Boolean(
        string="Enable Public Holiday Reminder",
        default=True,
        help="If enabled, a daily cron will email employees X days before a public holiday."
    )
    ph_reminder_days_before = fields.Integer(
        string="Days Before Holiday",
        default=1,
        help="How many days before the holiday the reminder should be sent."
    )
    ph_reminder_template_id = fields.Many2one(
        "mail.template",
        string="Reminder Email Template (optional)",
        help="If set, this template will be used. It can reference variables: "
             "'holiday_list_str' and 'target_date_str'. The template model should be 'res.company'."
    )


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    ph_reminder_active = fields.Boolean(related="company_id.ph_reminder_active", readonly=False)
    ph_reminder_days_before = fields.Integer(related="company_id.ph_reminder_days_before", readonly=False)
    ph_reminder_template_id = fields.Many2one(
        related="company_id.ph_reminder_template_id",
        readonly=False,
        comodel_name="mail.template"
    )


class HolidayReminder(models.AbstractModel):
    _name = "hr.public.holiday.reminder"
    _description = "Public Holiday Reminder Runner"

    @api.model
    def _company_local_day_bounds_utc(self, company, day_date):
        """
        Compute the start/end datetimes in UTC that cover a local 'day_date' for the company's timezone.
        This lets us match datetime-based leaves correctly, regardless of server timezone.
        """
        tz_name = (company.partner_id.tz or company.resource_calendar_id.tz or "UTC")
        try:
            local_tz = timezone(tz_name)
        except Exception:
            local_tz = UTC

        start_local = datetime.combine(day_date, pytime.min)
        end_local = datetime.combine(day_date, pytime.max)

        start_utc = local_tz.localize(start_local).astimezone(UTC)
        end_utc = local_tz.localize(end_local).astimezone(UTC)
        return start_utc, end_utc

    @api.model
    def _get_target_date(self, company):
        # Use user's context today; cron runs with admin usually. Convert using company tz for consistency.
        today = fields.Date.context_today(self.env.user)
        days_before = company.ph_reminder_days_before or 1
        return today + timedelta(days=days_before)

    @api.model
    def _find_public_holidays(self, company, target_date):
        """
        Returns a list of dicts like: [{'name': 'Diwali', 'date': '2026-11-01'}, ...]
        Checks both resource.calendar.leaves (global company leaves) and hr.leave.public.line (if installed).
        """
        res = []
        # A) resource.calendar.leaves: global company leaves with resource_id=False
        if self.env.get("resource.calendar.leaves"):
            start_utc, end_utc = self._company_local_day_bounds_utc(company, target_date)
            rc_leaves = self.env["resource.calendar.leaves"].sudo().search([
                ("company_id", "in", [False, company.id]),
                ("resource_id", "=", False),
                ("date_from", "<=", end_utc),
                ("date_to", ">=", start_utc),
            ])
            for leave in rc_leaves:
                res.append({
                    "name": leave.name or _("Public Holiday"),
                    "date": fields.Date.to_string(target_date),
                })

        # B) hr.leave.public.line: from community Public Holidays addon (if present)
        if self.env.get("hr.leave.public.line"):
            lines = self.env["hr.leave.public.line"].sudo().search([
                ("year_id.company_id", "in", [False, company.id]),
                ("date", "=", target_date),
            ])
            for line in lines:
                name = getattr(line, "name", False) or \
                       (getattr(line, "holiday_id", False) and line.holiday_id.name) or \
                       _("Public Holiday")
                res.append({
                    "name": name,
                    "date": fields.Date.to_string(target_date),
                })

        # Deduplicate by (name, date)
        unique = {(x["name"], x["date"]): x for x in res}
        return list(unique.values())

    @api.model
    def _collect_recipient_emails(self, company):
        """
        Collect all active employees' emails:
        - prefer work_email
        - fallback to linked user partner email
        """
        Employee = self.env["hr.employee"].sudo()
        employees = Employee.search([
            ("active", "=", True),
            ("company_id", "in", [False, company.id]),
        ])
        emails = set()
        for emp in employees:
            if emp.work_email:
                emails.add(emp.work_email.strip())
            elif emp.user_id and emp.user_id.partner_id and emp.user_id.partner_id.email:
                emails.add(emp.user_id.partner_id.email.strip())
        return sorted(e for e in emails if e)

    @api.model
    def _render_subject_body(self, company, holiday_list_str, target_date):
        """
        Use template if configured; else fallback to a default subject/body.
        Template model must be res.company; vars: holiday_list_str, target_date_str.
        """
        target_date_str = fields.Date.to_string(target_date)
        default_subject = _("Reminder: Public Holiday in {days} day(s) – {list}").format(
            days=company.ph_reminder_days_before or 1,
            list=holiday_list_str
        )
        default_body = _(
            "<p>Hello Team,</p>"
            "<p>This is a reminder that the following public holiday(s) occur on <strong>{date}</strong>: "
            "<strong>{list}</strong>.</p>"
            "<p>Enjoy your day off!<br/>— HR</p>"
        ).format(date=target_date_str, list=holiday_list_str)

        template = company.ph_reminder_template_id
        if not template:
            return default_subject, default_body

        # Ensure template is on model res.company for safe rendering
        if template.model != "res.company":
            return default_subject, default_body

        try:
            lang = company.partner_id.lang or "en_US"
            rendered_subject = template._render_field(
                "subject",
                [company.id],
                compute_lang=lang,
                additional_context={
                    "holiday_list_str": holiday_list_str,
                    "target_date_str": target_date_str,
                }
            )[company.id]
            rendered_body = template._render_field(
                "body_html",
                [company.id],
                compute_lang=lang,
                additional_context={
                    "holiday_list_str": holiday_list_str,
                    "target_date_str": target_date_str,
                }
            )[company.id]
            subject = rendered_subject or default_subject
            body = rendered_body or default_body
            return subject, body
        except Exception:
            # If any rendering quirk occurs, fall back.
            return default_subject, default_body

    @api.model
    def _send_emails(self, emails, subject, body_html):
        Mail = self.env["mail.mail"].sudo()
        for email in emails:
            mail = Mail.create({
                "email_to": email,
                "subject": subject,
                "body_html": body_html,
                "auto_delete": True,
            })
            mail.send()

    @api.model
    def run_cron(self):
        """
        Entry point for ir.cron.
        For each active company: if target day has holidays, notify all active employees.
        """
        companies = self.env["res.company"].sudo().search([("ph_reminder_active", "=", True)])
        for company in companies:
            target_date = self._get_target_date(company)
            holidays = self._find_public_holidays(company, target_date)

            if not holidays:
                continue

            holiday_list_str = ", ".join(f"{h['name']} ({h['date']})" for h in holidays)
            emails = self._collect_recipient_emails(company)
            if not emails:
                # Log and continue
                self.env["ir.logging"].sudo().create({
                    "name": "PublicHolidayReminder",
                    "type": "server",
                    "dbname": self.env.cr.dbname,
                    "level": "WARNING",
                    "message": f"[{company.name}] No recipients found.",
                    "path": "hr_public_holiday_reminder",
                    "func": "run_cron",
                    "line": 0,
                })
                continue

            subject, body_html = self._render_subject_body(company, holiday_list_str, target_date)
            self._send_emails(emails, subject, body_html)

            # Log success
            self.env["ir.logging"].sudo().create({
                "name": "PublicHolidayReminder",
                "type": "server",
                "dbname": self.env.cr.dbname,
                "level": "INFO",
                "message": f"[{company.name}] Sent reminder to {len(emails)} recipients: {holiday_list_str}",
                "path": "hr_public_holiday_reminder",
                "func": "run_cron",
                "line": 0,
            })
# hr_public_holiday_reminder/__manifest__.py
{
    "name": "Public Holiday Reminder (HR)",
    "summary": "Email employees X days before public holidays (Time Off)",
    "version": "16.0.1.0.0",  # Adjust to your Odoo major version: 14.0/15.0/16.0/17.0
    "category": "Human Resources",
    "license": "LGPL-3",
    "author": "Your Company",
    "website": "https://yourcompany.example.com",
    "depends": ["base", "mail", "hr", "hr_holidays", "resource"],
    "data": [
        "data/mail_template.xml",
        "data/ir_cron.xml",
        "views/res_config_settings_views.xml",
        "security/ir.model.access.csv",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
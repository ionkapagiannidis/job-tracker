"""Send an HTML + plain-text email via SMTP (Gmail: smtp.gmail.com:465 + an App Password)."""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from . import config


class MailConfigError(RuntimeError):
    pass


def send_mail(subject: str, html: str, text: str, to: str | None = None) -> None:
    to = to or config.EMAIL_TO
    if not config.SMTP_USER or not config.SMTP_PASS:
        raise MailConfigError(
            "SMTP_USER / SMTP_PASS not set in vc-tracker/.env - email skipped. "
            "Copy .env.example to .env and add a Gmail app password.")
    sender = config.EMAIL_FROM or config.SMTP_USER

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("VC Tracker", sender))
    msg["To"] = to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="vc-tracker.local")
    msg.set_content(text or "", charset="utf-8")
    msg.add_alternative(html or "", subtype="html", charset="utf-8")

    ctx = ssl.create_default_context()
    if config.SMTP_PORT == 465:
        with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=ctx, timeout=30) as s:
            s.login(config.SMTP_USER, config.SMTP_PASS)
            s.send_message(msg)
    else:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
            s.ehlo()
            s.starttls(context=ctx)
            s.ehlo()
            s.login(config.SMTP_USER, config.SMTP_PASS)
            s.send_message(msg)

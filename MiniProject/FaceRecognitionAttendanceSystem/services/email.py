# Purpose: SMTP/console password-reset delivery, email settings, and delivery audit logging.
# References: used by routes/auth.py and routes/main.py; renders templates/emails/password_reset.html.

import html
import json
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TypedDict
from uuid import uuid4
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, render_template


class EmailDeliveryError(RuntimeError):
    """Raised when an email cannot be configured or delivered."""


EMAIL_SETTING_DEFAULTS = {
    'password_reset_email_mode': 'console',
    'smtp_host': '',
    'smtp_port': '587',
    'smtp_use_tls': 'true',
    'smtp_use_ssl': 'false',
    'smtp_username': '',
    'mail_default_sender': '',
    'smtp_password_encrypted': '',
}


class PasswordResetEmailSettings(TypedDict):
    password_reset_email_mode: str
    smtp_host: str
    smtp_port: int
    smtp_use_tls: bool
    smtp_use_ssl: bool
    smtp_username: str
    mail_default_sender: str
    smtp_password_configured: bool


class EmailSettingsUpdate(TypedDict):
    mode: str
    smtp_host: str
    smtp_port: int
    smtp_use_tls: bool
    smtp_use_ssl: bool
    smtp_username: str
    mail_default_sender: str


class _PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self):
        stream = super()._open()
        if os.name == 'posix':
            os.chmod(self.baseFilename, 0o600)
        return stream


def configure_email_audit_logging(app):
    """Configure a private rotating log for redacted email delivery records."""
    log_path = Path(app.config['EMAIL_AUDIT_LOG']).expanduser()
    if not log_path.is_absolute():
        log_path = Path(app.root_path) / log_path
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    logger = logging.getLogger(
        f'faceattendance.email_audit.{uuid4().hex}'
    )
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = _PrivateRotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding='utf-8',
    )
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
    logger.addHandler(handler)
    app.extensions['email_audit_logger'] = logger


def load_password_reset_settings() -> PasswordResetEmailSettings:
    """Load reset-email settings without returning the encrypted password."""
    from models import SystemSetting

    settings = EMAIL_SETTING_DEFAULTS.copy()
    rows = SystemSetting.query.filter(
        SystemSetting.key.in_(EMAIL_SETTING_DEFAULTS)
    ).all()
    for row in rows:
        settings[row.key] = row.value

    try:
        smtp_port = int(settings['smtp_port'])
    except (TypeError, ValueError) as error:
        raise EmailDeliveryError('The saved SMTP port is invalid.') from error
    if not 1 <= smtp_port <= 65535:
        raise EmailDeliveryError('The saved SMTP port is outside the valid range.')
    if settings['password_reset_email_mode'] not in {
        'console',
        'smtp',
        'both',
    }:
        raise EmailDeliveryError('Saved password-reset email mode is invalid.')

    return {
        'password_reset_email_mode': settings['password_reset_email_mode'],
        'smtp_host': settings['smtp_host'],
        'smtp_port': smtp_port,
        'smtp_use_tls': settings['smtp_use_tls'].lower() in {
            '1', 'true', 'yes', 'on'
        },
        'smtp_use_ssl': settings['smtp_use_ssl'].lower() in {
            '1', 'true', 'yes', 'on'
        },
        'smtp_username': settings['smtp_username'],
        'mail_default_sender': settings['mail_default_sender'],
        'smtp_password_configured': bool(
            settings['smtp_password_encrypted']
        ),
    }


def save_password_reset_settings(
    settings: EmailSettingsUpdate,
    password='',
    clear_password=False,
):
    """Persist SMTP settings, encrypting any supplied password before storage."""
    from extensions import db
    from models import SystemSetting

    password_setting = SystemSetting.query.filter_by(
        key='smtp_password_encrypted'
    ).first()
    encrypted_password = password_setting.value if password_setting else ''
    if clear_password:
        encrypted_password = ''
    elif password:
        encrypted_password = encrypt_smtp_password(password)
    elif encrypted_password and settings['mode'] in {'smtp', 'both'}:
        decrypt_smtp_password(encrypted_password)

    values = {
        'password_reset_email_mode': settings['mode'],
        'smtp_host': settings['smtp_host'],
        'smtp_port': str(settings['smtp_port']),
        'smtp_use_tls': str(settings['smtp_use_tls']).lower(),
        'smtp_use_ssl': str(settings['smtp_use_ssl']).lower(),
        'smtp_username': settings['smtp_username'],
        'mail_default_sender': settings['mail_default_sender'],
        'smtp_password_encrypted': encrypted_password,
    }
    for key, value in values.items():
        setting = SystemSetting.query.filter_by(key=key).first()
        if setting is None:
            db.session.add(SystemSetting(key=key, value=value))
        else:
            setting.value = value


def encrypt_smtp_password(password):
    """Encrypt an SMTP password using the separately stored master key."""
    return _get_fernet().encrypt(password.encode('utf-8')).decode('ascii')


def decrypt_smtp_password(encrypted_password):
    """Decrypt an SMTP password read from the settings database."""
    try:
        return _get_fernet().decrypt(
            encrypted_password.encode('ascii')
        ).decode('utf-8')
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as error:
        raise EmailDeliveryError(
            'Unable to decrypt the saved SMTP password. Check SMTP_ENCRYPTION_KEY.'
        ) from error


def _get_fernet():
    key = current_app.config.get('SMTP_ENCRYPTION_KEY')
    if not key:
        raise EmailDeliveryError(
            'SMTP_ENCRYPTION_KEY is missing. Run setup_environment.py first.'
        )
    try:
        return Fernet(key.encode('ascii'))
    except (ValueError, UnicodeEncodeError) as error:
        raise EmailDeliveryError(
            'SMTP_ENCRYPTION_KEY is invalid. Run setup_environment.py to configure it.'
        ) from error


def deliver_password_reset_email(recipient, reset_url) -> str:
    """Deliver via SMTP, Console, or SMTP plus a development preview."""
    settings = load_password_reset_settings()
    mode = settings['password_reset_email_mode']
    if mode not in {'console', 'smtp', 'both'}:
        raise EmailDeliveryError(
            'Password-reset email mode must be console, smtp, or both.'
        )
    if not recipient or '\r' in recipient or '\n' in recipient:
        raise EmailDeliveryError('The recipient email address is invalid.')

    subject, text_body, html_body = _render_password_reset_content(reset_url)
    event_id = uuid4().hex
    app_env = current_app.config.get('APP_ENV', 'development')

    if mode in {'console', 'both'} and app_env != 'development':
        _write_email_audit(
            event_id,
            mode,
            recipient,
            subject,
            text_body,
            html_body,
            reset_url,
            'blocked',
            'Console delivery is available only in development.',
        )
        raise EmailDeliveryError(
            'Console delivery is available only in development. Configure SMTP.'
        )

    if mode in {'console', 'both'}:
        _write_console_preview(event_id, recipient, subject, text_body)
    if mode == 'console':
        _write_email_audit(
            event_id,
            mode,
            recipient,
            subject,
            text_body,
            html_body,
            reset_url,
            'console',
        )
        return mode

    try:
        smtp_settings = _get_configured_smtp_settings(settings)
        message = _build_email_message(
            recipient,
            smtp_settings['sender'],
            subject,
            text_body,
            html_body,
        )
        _send_smtp_message(message, smtp_settings)
    except EmailDeliveryError as error:
        _write_email_audit(
            event_id,
            mode,
            recipient,
            subject,
            text_body,
            html_body,
            reset_url,
            'failed',
            type(error).__name__,
        )
        raise

    _write_email_audit(
        event_id,
        mode,
        recipient,
        subject,
        text_body,
        html_body,
        reset_url,
        'sent',
    )
    return mode


def _load_encrypted_smtp_password():
    from models import SystemSetting

    setting = SystemSetting.query.filter_by(
        key='smtp_password_encrypted'
    ).first()
    return setting.value if setting else ''


def _get_configured_smtp_settings(settings):
    if settings['smtp_use_tls'] and settings['smtp_use_ssl']:
        raise EmailDeliveryError(
            'Configure either SMTP STARTTLS or implicit SSL, not both.'
        )

    encrypted_password = _load_encrypted_smtp_password()
    password = (
        decrypt_smtp_password(encrypted_password)
        if encrypted_password
        else ''
    )
    return {
        'host': settings['smtp_host'],
        'port': settings['smtp_port'],
        'use_tls': settings['smtp_use_tls'],
        'use_ssl': settings['smtp_use_ssl'],
        'username': settings['smtp_username'],
        'password': password,
        'sender': settings['mail_default_sender'],
        'timeout': current_app.config.get('SMTP_TIMEOUT', 10),
    }


def _render_password_reset_content(reset_url):
    reset_link = urlsplit(reset_url)
    if reset_link.scheme not in {'http', 'https'} or not reset_link.netloc:
        raise EmailDeliveryError(
            'PUBLIC_BASE_URL must produce an absolute HTTP(S) reset link.'
        )

    subject = 'Reset your Face Attendance System password'
    text_body = (
        'We received a request to reset your password. '
        f'Use this link within one hour: {reset_url}\n\n'
        'If you did not request a password reset, you can ignore this email.'
    )
    html_body = render_template(
        'emails/password_reset.html',
        reset_url=reset_url,
    )
    return subject, text_body, html_body


def _build_email_message(recipient, sender, subject, text_body, html_body):
    if not recipient or '\r' in recipient or '\n' in recipient:
        raise EmailDeliveryError('The recipient email address is invalid.')
    if not sender or '\r' in sender or '\n' in sender:
        raise EmailDeliveryError(
            'An SMTP sender address must be configured by an admin.'
        )

    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = sender
    message['To'] = recipient
    message.set_content(text_body)
    message.add_alternative(html_body, subtype='html')
    return message


def _validate_smtp_settings(smtp_settings):
    host = smtp_settings['host']
    port = smtp_settings['port']
    username = smtp_settings['username']
    password = smtp_settings['password']
    use_tls = smtp_settings['use_tls']
    use_ssl = smtp_settings['use_ssl']

    if not host:
        raise EmailDeliveryError(
            'An SMTP host must be configured by an admin.'
        )
    if not 1 <= int(port) <= 65535:
        raise EmailDeliveryError('SMTP port must be between 1 and 65535.')
    if bool(username) != bool(password):
        raise EmailDeliveryError(
            'SMTP username and password must both be configured.'
        )
    if use_tls and use_ssl:
        raise EmailDeliveryError(
            'Configure either SMTP STARTTLS or implicit SSL, not both.'
        )


def _send_smtp_message(message, smtp_settings):
    _validate_smtp_settings(smtp_settings)
    host = smtp_settings['host']
    port = smtp_settings['port']
    username = smtp_settings['username']
    password = smtp_settings['password']
    use_tls = smtp_settings['use_tls']
    use_ssl = smtp_settings['use_ssl']

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(
                host,
                port,
                timeout=smtp_settings['timeout'],
                context=ssl.create_default_context(),
            ) as server:
                _authenticate_and_send(server, username, password, message)
        else:
            with smtplib.SMTP(
                host,
                port,
                timeout=smtp_settings['timeout'],
            ) as server:
                if use_tls:
                    server.starttls(context=ssl.create_default_context())
                _authenticate_and_send(server, username, password, message)
    except (OSError, smtplib.SMTPException) as error:
        raise EmailDeliveryError('SMTP email delivery failed.') from error


def send_password_reset_email(recipient, reset_url, smtp_settings):
    """Send a password reset email using the supplied SMTP settings."""
    subject, text_body, html_body = _render_password_reset_content(reset_url)
    message = _build_email_message(
        recipient,
        smtp_settings['sender'],
        subject,
        text_body,
        html_body,
    )
    _send_smtp_message(message, smtp_settings)


def _write_console_preview(event_id, recipient, subject, text_body):
    current_app.logger.info(
        'Password reset email preview (development only) [%s]\n'
        'To: %s\nSubject: %s\n%s',
        event_id,
        recipient,
        subject,
        text_body,
    )


def _mask_recipient(recipient):
    local_part, separator, domain = recipient.rpartition('@')
    if not separator or not local_part or not domain:
        return '[invalid-address]'
    return f'{local_part[0]}***@{domain}'


def _redact_reset_url(content, reset_url):
    redacted = '[REDACTED RESET URL]'
    content = content.replace(reset_url, redacted)
    return content.replace(html.escape(reset_url, quote=True), redacted)


def _write_email_audit(
    event_id,
    mode,
    recipient,
    subject,
    text_body,
    html_body,
    reset_url,
    status,
    failure_type=None,
):
    logger = current_app.extensions.get('email_audit_logger')
    if logger is None:
        raise EmailDeliveryError(
            'Email audit logging is not configured for this application.'
        )
    record = {
        'event_id': event_id,
        'mode': mode,
        'status': status,
        'recipient': _mask_recipient(recipient),
        'subject': subject,
        'text_body': _redact_reset_url(text_body, reset_url),
        'html_body': _redact_reset_url(html_body, reset_url),
    }
    if failure_type:
        record['failure_type'] = failure_type
    logger.info(json.dumps(record, ensure_ascii=False, sort_keys=True))


def _authenticate_and_send(server, username, password, message):
    if username:
        server.login(username, password)
    refused_recipients = server.send_message(message)
    if refused_recipients:
        raise smtplib.SMTPRecipientsRefused(refused_recipients)

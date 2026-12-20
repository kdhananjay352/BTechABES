# Purpose: Tests email delivery and settings behavior implemented in services/email.py.

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from extensions import db
from models import SystemSetting

from services.email import (
    EmailDeliveryError,
    EmailSettingsUpdate,
    configure_email_audit_logging,
    deliver_password_reset_email,
    decrypt_smtp_password,
    encrypt_smtp_password,
    load_password_reset_settings,
    save_password_reset_settings,
    send_password_reset_email,
)


class PasswordResetEmailTests(unittest.TestCase):
    def setUp(self):
        self.audit_directory = tempfile.TemporaryDirectory()
        self.audit_log_path = Path(self.audit_directory.name) / 'email.log'
        self.app = Flask(__name__, template_folder='../templates')
        self.app.config.update(
            SMTP_ENCRYPTION_KEY='',
            APP_ENV='development',
            EMAIL_AUDIT_LOG=str(self.audit_log_path),
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        configure_email_audit_logging(self.app)
        db.init_app(self.app)
        with self.app.app_context():
            db.create_all()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        logger = self.app.extensions['email_audit_logger']
        for handler in logger.handlers:
            handler.close()
            logger.removeHandler(handler)
        self.audit_directory.cleanup()

    @patch(
        'services.email.load_password_reset_settings',
        return_value={'password_reset_email_mode': 'console'},
    )
    def test_console_mode_logs_reset_link_without_sending_email(self, _load_settings):
        reset_url = 'http://127.0.0.1:8080/reset/token'

        with self.app.app_context(), self.assertLogs(self.app.logger) as logs:
            delivery_mode = deliver_password_reset_email(
                'user@example.test',
                reset_url,
            )

        self.assertEqual(delivery_mode, 'console')
        self.assertIn(reset_url, logs.output[0])
        audit_entry = json.loads(
            self.audit_log_path.read_text(encoding='utf-8').split(' ', 2)[2]
        )
        self.assertEqual(audit_entry['status'], 'console')
        self.assertEqual(audit_entry['recipient'], 'u***@example.test')
        self.assertNotIn(reset_url, self.audit_log_path.read_text())
        self.assertIn('[REDACTED RESET URL]', audit_entry['text_body'])

    @patch('services.email.smtplib.SMTP')
    def test_sends_plain_and_html_reset_email(self, smtp_class):
        smtp_class.return_value.__enter__.return_value.send_message.return_value = {}

        with self.app.app_context():
            send_password_reset_email(
                'user@example.test',
                'https://example.test/reset/token',
                {
                    'host': 'localhost',
                    'port': 1025,
                    'username': '',
                    'password': '',
                    'use_tls': False,
                    'use_ssl': False,
                    'sender': 'attendance@example.test',
                    'timeout': 2,
                },
            )

        smtp_class.assert_called_once_with('localhost', 1025, timeout=2)
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.send_message.assert_called_once()
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(message['To'], 'user@example.test')
        self.assertIn('https://example.test/reset/token', message.get_body(
            preferencelist=('plain',)
        ).get_content())
        self.assertIn('https://example.test/reset/token', message.get_body(
            preferencelist=('html',)
        ).get_content())

    def test_requires_host_and_sender_configuration(self):
        with self.app.app_context(), self.assertRaises(EmailDeliveryError):
            send_password_reset_email(
                'user@example.test',
                'https://example.test/reset/token',
                {
                    'host': '',
                    'port': 1025,
                    'username': '',
                    'password': '',
                    'use_tls': False,
                    'use_ssl': False,
                    'sender': '',
                    'timeout': 2,
                },
            )

    def test_requires_absolute_http_reset_link(self):
        with self.app.app_context(), self.assertRaises(EmailDeliveryError):
            send_password_reset_email(
                'user@example.test',
                '/reset/token',
                {
                    'host': 'localhost',
                    'port': 1025,
                    'username': '',
                    'password': '',
                    'use_tls': False,
                    'use_ssl': False,
                    'sender': 'attendance@example.test',
                    'timeout': 2,
                },
            )

    def test_rejects_recipient_header_injection(self):
        with self.app.app_context(), self.assertRaises(EmailDeliveryError):
            send_password_reset_email(
                'user@example.test\r\nBcc: other@example.test',
                'https://example.test/reset/token',
                {
                    'host': 'localhost',
                    'port': 1025,
                    'username': '',
                    'password': '',
                    'use_tls': False,
                    'use_ssl': False,
                    'sender': 'attendance@example.test',
                    'timeout': 2,
                },
            )

    @patch('services.email.smtplib.SMTP')
    def test_reports_smtp_delivery_errors(self, smtp_class):
        smtp_class.return_value.__enter__.return_value.send_message.side_effect = (
            OSError('connection refused')
        )

        with self.app.app_context(), self.assertRaises(EmailDeliveryError):
            send_password_reset_email(
                'user@example.test',
                'https://example.test/reset/token',
                {
                    'host': 'localhost',
                    'port': 1025,
                    'username': '',
                    'password': '',
                    'use_tls': False,
                    'use_ssl': False,
                    'sender': 'attendance@example.test',
                    'timeout': 2,
                },
            )

    @patch('services.email.smtplib.SMTP')
    def test_reports_refused_recipient(self, smtp_class):
        smtp_class.return_value.__enter__.return_value.send_message.return_value = {
            'user@example.test': (550, b'recipient rejected')
        }

        with self.app.app_context(), self.assertRaises(EmailDeliveryError):
            send_password_reset_email(
                'user@example.test',
                'https://example.test/reset/token',
                {
                    'host': 'localhost',
                    'port': 1025,
                    'username': '',
                    'password': '',
                    'use_tls': False,
                    'use_ssl': False,
                    'sender': 'attendance@example.test',
                    'timeout': 2,
                },
            )

    def test_smtp_password_is_encrypted_and_decryptable(self):
        from cryptography.fernet import Fernet

        self.app.config['SMTP_ENCRYPTION_KEY'] = Fernet.generate_key().decode('ascii')
        with self.app.app_context():
            encrypted = encrypt_smtp_password('sample-app-password')
            self.assertNotEqual(encrypted, 'sample-app-password')
            self.assertEqual(
                decrypt_smtp_password(encrypted),
                'sample-app-password',
            )

    def test_password_reset_settings_default_to_console(self):
        with self.app.app_context():
            settings = load_password_reset_settings()

        self.assertEqual(settings['password_reset_email_mode'], 'console')
        self.assertFalse(settings['smtp_password_configured'])

    @patch('services.email.smtplib.SMTP')
    def test_saved_smtp_password_is_encrypted_and_used_for_delivery(self, smtp_class):
        from cryptography.fernet import Fernet

        self.app.config['SMTP_ENCRYPTION_KEY'] = Fernet.generate_key().decode('ascii')
        smtp_class.return_value.__enter__.return_value.send_message.return_value = {}
        settings: EmailSettingsUpdate = {
            'mode': 'both',
            'smtp_host': 'smtp.example.test',
            'smtp_port': 587,
            'smtp_use_tls': True,
            'smtp_use_ssl': False,
            'smtp_username': 'mailer@example.test',
            'mail_default_sender': 'attendance@example.test',
        }

        with self.app.app_context():
            save_password_reset_settings(settings, password='secret-app-password')
            db.session.commit()
            saved_value = SystemSetting.query.filter_by(
                key='smtp_password_encrypted'
            ).one().value
            loaded_settings = load_password_reset_settings()
            reset_url = 'https://example.test/reset/token'
            with self.assertLogs(self.app.logger) as logs:
                deliver_password_reset_email('user@example.test', reset_url)

        self.assertNotEqual(saved_value, 'secret-app-password')
        self.assertTrue(loaded_settings['smtp_password_configured'])
        self.assertNotIn('smtp_password_encrypted', loaded_settings)
        with self.app.app_context():
            self.assertEqual(
                decrypt_smtp_password(saved_value),
                'secret-app-password',
            )
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.login.assert_called_once_with(
            'mailer@example.test',
            'secret-app-password',
        )
        self.assertIn(reset_url, logs.output[0])
        sent_message = smtp.send_message.call_args.args[0]
        self.assertIn(
            reset_url,
            sent_message.get_body(preferencelist=('plain',)).get_content(),
        )
        audit_entry = json.loads(
            self.audit_log_path.read_text(encoding='utf-8').split(' ', 2)[2]
        )
        self.assertEqual(audit_entry['mode'], 'both')
        self.assertEqual(audit_entry['status'], 'sent')
        self.assertNotIn(reset_url, self.audit_log_path.read_text())
        self.assertIn('[REDACTED RESET URL]', audit_entry['html_body'])

    @patch('services.email.smtplib.SMTP')
    def test_both_mode_is_blocked_outside_development(self, smtp_class):
        self.app.config['APP_ENV'] = 'production'
        reset_url = 'https://example.test/reset/secret-token'

        with self.app.app_context():
            save_password_reset_settings({
                'mode': 'both',
                'smtp_host': 'smtp.example.test',
                'smtp_port': 587,
                'smtp_use_tls': True,
                'smtp_use_ssl': False,
                'smtp_username': '',
                'mail_default_sender': 'attendance@example.test',
            })
            db.session.commit()

            with self.assertRaisesRegex(EmailDeliveryError, 'development'):
                deliver_password_reset_email(
                    'user@example.test',
                    reset_url,
                )

        smtp_class.assert_not_called()
        audit_entry = json.loads(
            self.audit_log_path.read_text(encoding='utf-8').split(' ', 2)[2]
        )
        self.assertEqual(audit_entry['status'], 'blocked')
        self.assertNotIn(reset_url, self.audit_log_path.read_text())


if __name__ == '__main__':
    unittest.main()

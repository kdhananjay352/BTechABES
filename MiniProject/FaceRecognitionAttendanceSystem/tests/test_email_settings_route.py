# Purpose: Tests email settings routes in routes/main.py and persistence in services/email.py.

import re
import unittest

from cryptography.fernet import Fernet
from flask import Flask

from extensions import csrf, db, login_manager
from models import SystemSetting, User
from rate_limiter import limiter
from routes.auth import auth_bp
from routes.main import main_bp
from services.email import load_password_reset_settings, save_password_reset_settings


class EmailSettingsRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder='../templates')
        self.app.config.update(
            SECRET_KEY='test-secret',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SMTP_ENCRYPTION_KEY=Fernet.generate_key().decode('ascii'),
            WTF_CSRF_ENABLED=False,
            RATELIMIT_ENABLED=False,
        )
        db.init_app(self.app)
        login_manager.init_app(self.app)
        csrf.init_app(self.app)
        limiter.init_app(self.app)
        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(main_bp)

        with self.app.app_context():
            db.create_all()
            admin = User(
                username='admin',
                email='admin@example.test',
                role='admin',
                is_active=True,
            )
            admin.set_password('long-enough-admin-password')
            db.session.add(admin)
            save_password_reset_settings(
                {
                    'mode': 'smtp',
                    'smtp_host': 'smtp.example.test',
                    'smtp_port': 465,
                    'smtp_use_tls': False,
                    'smtp_use_ssl': True,
                    'smtp_username': 'mailer@example.test',
                    'mail_default_sender': 'attendance@example.test',
                },
                password='smtp-secret',
            )
            db.session.commit()
            self.admin_id = admin.id
            self.saved_password = SystemSetting.query.filter_by(
                key='smtp_password_encrypted'
            ).one().value

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def _logged_in_client(self):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(self.admin_id)
            session['_fresh'] = True
        return client

    def test_smtp_fields_follow_delivery_mode_and_console_preserves_settings(self):
        client = self._logged_in_client()
        smtp_page = client.get('/settings')
        self.assertEqual(smtp_page.status_code, 200)
        self.assertNotRegex(
            smtp_page.get_data(as_text=True),
            re.compile(
                r'<fieldset[^>]*id="smtp-config-fields"[^>]*(disabled|hidden)'
            ),
        )
        self.assertRegex(
            smtp_page.get_data(as_text=True),
            re.compile(
                r'<div[^>]*id="console-delivery-help"[^>]*hidden'
            ),
        )

        response = client.post(
            '/settings',
            data={
                'password_reset_email_mode': 'console',
                'theme_preference': 'dark',
                'email_notifications': 'on',
                'camera_source': '0',
                'cooldown_mins': '5',
                'ai_threshold': '0.4',
                'shift_duration': '8.5',
                'session_timeout': '10',
            },
        )
        self.assertEqual(response.status_code, 302)

        console_page = client.get('/settings')
        self.assertRegex(
            console_page.get_data(as_text=True),
            re.compile(
                r'<fieldset[^>]*id="smtp-config-fields"[^>]*disabled[^>]*hidden'
            ),
        )
        self.assertNotRegex(
            console_page.get_data(as_text=True),
            re.compile(
                r'<div[^>]*id="console-delivery-help"[^>]*hidden'
            ),
        )
        with self.app.app_context():
            settings = load_password_reset_settings()
            encrypted_password = SystemSetting.query.filter_by(
                key='smtp_password_encrypted'
            ).one().value

        self.assertEqual(settings['password_reset_email_mode'], 'console')
        self.assertEqual(settings['smtp_host'], 'smtp.example.test')
        self.assertEqual(settings['smtp_port'], 465)
        self.assertTrue(settings['smtp_use_ssl'])
        self.assertEqual(settings['smtp_username'], 'mailer@example.test')
        self.assertTrue(settings['smtp_password_configured'])
        self.assertEqual(encrypted_password, self.saved_password)

    def test_both_mode_saves_smtp_settings_and_shows_preview_notice(self):
        client = self._logged_in_client()
        response = client.post(
            '/settings',
            data={
                'password_reset_email_mode': 'both',
                'theme_preference': 'dark',
                'email_notifications': 'on',
                'camera_source': '0',
                'cooldown_mins': '5',
                'ai_threshold': '0.4',
                'shift_duration': '8.5',
                'session_timeout': '10',
                'smtp_host': 'smtp.example.test',
                'smtp_port': '465',
                'smtp_security': 'ssl',
                'smtp_username': 'mailer@example.test',
                'mail_default_sender': 'attendance@example.test',
            },
        )
        self.assertEqual(response.status_code, 302)

        with self.app.app_context():
            settings = load_password_reset_settings()

        self.assertEqual(settings['password_reset_email_mode'], 'both')
        self.assertEqual(settings['smtp_host'], 'smtp.example.test')
        self.assertEqual(settings['smtp_port'], 465)
        self.assertTrue(settings['smtp_use_ssl'])

        page = client.get('/settings').get_data(as_text=True)
        self.assertRegex(page, re.compile(r'<option value="both"[^>]*selected'))
        self.assertRegex(page, re.compile(r'<div[^>]*id="both-delivery-help"'))
        self.assertNotRegex(
            page,
            re.compile(r'<fieldset[^>]*id="smtp-config-fields"[^>]*(disabled|hidden)'),
        )


if __name__ == '__main__':
    unittest.main()

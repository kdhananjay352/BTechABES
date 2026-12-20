# Purpose: Integration tests for password recovery routes in routes/auth.py and services/email.py.

import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from extensions import csrf, db, login_manager
from models import User
from rate_limiter import limiter
from routes.auth import auth_bp
from routes.main import main_bp
from services.email import EmailDeliveryError


class ForgotPasswordRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(
            __name__,
            template_folder=str(
                Path(__file__).resolve().parents[1] / 'templates'
            ),
        )
        self.app.config.update(
            SECRET_KEY='test-secret',
            PUBLIC_BASE_URL='https://attendance.example.test',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            WTF_CSRF_ENABLED=False,
            RATELIMIT_ENABLED=False,
            TESTING=True,
        )

        db.init_app(self.app)
        login_manager.init_app(self.app)
        csrf.init_app(self.app)
        limiter.init_app(self.app)
        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(main_bp)

        with self.app.app_context():
            db.create_all()

        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def create_user(self, email):
        user = User(
            username='student',
            email=email,
            role='student',
            is_active=True,
        )
        user.set_password('long-enough-password')
        db.session.add(user)
        db.session.commit()
        return user

    def test_unknown_email_shows_error_without_sending_reset_link(self):
        with patch(
            'routes.auth.deliver_password_reset_email',
            return_value='smtp',
        ) as send_email:
            response = self.client.post(
                '/forgot-password',
                data={'email': 'missing@example.test'},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Email address not found.', response.data)
        self.assertIn(b'value="missing@example.test"', response.data)
        send_email.assert_not_called()

    def test_existing_email_receives_a_reset_link(self):
        with self.app.app_context():
            self.create_user('student@example.test')

        with patch('routes.auth.deliver_password_reset_email') as send_email:
            response = self.client.post(
                '/forgot-password',
                data={'email': '  STUDENT@example.test  '},
                follow_redirects=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b'Password reset instructions have been sent to your registered email address. Please check your inbox.',
            response.data,
        )
        send_email.assert_called_once()
        recipient, reset_link = send_email.call_args.args
        self.assertEqual(recipient, 'student@example.test')
        self.assertTrue(
            reset_link.startswith(
                'https://attendance.example.test/reset-password/'
            )
        )

    def test_console_delivery_message_points_to_the_application_console(self):
        with self.app.app_context():
            self.create_user('student@example.test')

        with patch(
            'routes.auth.deliver_password_reset_email',
            return_value='console',
        ):
            response = self.client.post(
                '/forgot-password',
                data={'email': 'student@example.test'},
                follow_redirects=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b'for your registered email were generated. Please check the application console',
            response.data,
        )

    def test_email_delivery_failure_is_reported_to_the_user(self):
        with self.app.app_context():
            self.create_user('student@example.test')

        with patch(
            'routes.auth.deliver_password_reset_email',
            side_effect=EmailDeliveryError('delivery failed'),
        ):
            response = self.client.post(
                '/forgot-password',
                data={'email': 'student@example.test'},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Unable to send password reset instructions', response.data)
        self.assertNotIn(
            b'Password reset instructions have been sent',
            response.data,
        )


if __name__ == '__main__':
    unittest.main()

# Purpose: Tests admin provisioning behavior implemented in create_admin.py.

import unittest

from flask import Flask
from extensions import db
from models import User

from create_admin import provision_admin_user


class AdminProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(self.app)
        with self.app.app_context():
            db.create_all()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def test_creates_admin_with_hashed_password(self):
        with self.app.app_context():
            admin = provision_admin_user(
                'AdminUser',
                'Admin@example.test',
                'a-secure-admin-password',
            )

            self.assertEqual(admin.username, 'adminuser')
            self.assertEqual(admin.email, 'admin@example.test')
            self.assertEqual(admin.role, 'admin')
            self.assertTrue(admin.is_active)
            self.assertNotEqual(admin.password_hash, 'a-secure-admin-password')
            self.assertTrue(admin.check_password('a-secure-admin-password'))

    def test_rejects_duplicate_account_and_short_password(self):
        with self.app.app_context():
            provision_admin_user(
                'adminuser',
                'admin@example.test',
                'a-secure-admin-password',
            )

            with self.assertRaisesRegex(ValueError, 'already exists'):
                provision_admin_user(
                    'ADMINUSER',
                    'another@example.test',
                    'a-secure-admin-password',
                )
            with self.assertRaisesRegex(ValueError, 'at least 12 characters'):
                provision_admin_user('other', 'other@example.test', 'short')

            self.assertEqual(User.query.count(), 1)


if __name__ == '__main__':
    unittest.main()

# Purpose: Integration tests for notification flows in routes/auth.py and routes/main.py.

import re
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from flask import Flask

from extensions import csrf, db, login_manager
from models import (
    AttendanceRecord,
    Course,
    Department,
    Notification,
    Student,
    User,
)
from rate_limiter import limiter
from routes.auth import auth_bp, get_reset_serializer
from routes.main import global_frames, main_bp


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = Flask(
            __name__,
            template_folder=str(
                Path(__file__).resolve().parents[1] / 'templates'
            ),
        )
        self.app.config.update(
            SECRET_KEY='test-secret',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            WTF_CSRF_ENABLED=False,
            RATELIMIT_ENABLED=False,
            TESTING=True,
            UPLOAD_FOLDER_FACES=str(Path(self.temp_dir.name) / 'faces'),
            UPLOAD_FOLDER_ENCODINGS=str(Path(self.temp_dir.name) / 'encodings'),
        )
        Path(self.app.config['UPLOAD_FOLDER_FACES']).mkdir()
        Path(self.app.config['UPLOAD_FOLDER_ENCODINGS']).mkdir()

        db.init_app(self.app)
        login_manager.init_app(self.app)
        csrf.init_app(self.app)
        limiter.init_app(self.app)
        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(main_bp)

        with self.app.app_context():
            db.create_all()

        self.user_ids = []
        self.client = self.app.test_client()

    def tearDown(self):
        for user_id in self.user_ids:
            global_frames.pop(user_id, None)
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        self.temp_dir.cleanup()

    def create_user(self, username, role='student', is_active=True):
        user = User(
            username=username,
            email=f'{username}@example.test',
            role=role,
            is_active=is_active,
        )
        user.set_password('long-enough-password')
        db.session.add(user)
        db.session.flush()
        self.user_ids.append(user.id)
        return user

    def login_as(self, user_id):
        with self.client.session_transaction() as session:
            session['_user_id'] = str(user_id)
            session['_fresh'] = True

    def add_notification(
        self,
        user_id,
        title,
        status='unread',
        category='attendance',
        created_at=None,
    ):
        notification = Notification(
            user_id=user_id,
            category=category,
            title=title,
            message=f'Message for {title}',
            status=status,
            created_at=created_at or datetime.now(),
        )
        db.session.add(notification)
        db.session.flush()
        return notification

    def test_inbox_shows_only_ten_recent_uncleared_user_notifications(self):
        with self.app.app_context():
            user = self.create_user('student')
            for index in range(12):
                self.add_notification(
                    user.id,
                    f'Notice {index}',
                    created_at=datetime.now() + timedelta(seconds=index),
                )
            self.add_notification(user.id, 'Archived notice', status='cleared')
            other_user = self.create_user('other')
            self.add_notification(other_user.id, 'Another user notice')
            db.session.commit()
            self.login_as(user.id)

        response = self.client.get('/notifications')
        dropdown = response.data.split(
            b'<main class="container py-4">', maxsplit=1
        )[0]

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Notice 11', dropdown)
        self.assertIn(b'Notice 2', dropdown)
        self.assertNotIn(b'Notice 1</h3>', dropdown)
        self.assertIn(b'data-has-more="true"', dropdown)
        self.assertIn(b'Notice 1</h2>', response.data)
        self.assertNotIn(b'Archived notice', response.data)
        self.assertNotIn(b'Another user notice', response.data)

    def test_short_dropdown_hides_full_inbox_link(self):
        with self.app.app_context():
            user = self.create_user('student')
            self.add_notification(user.id, 'First notice')
            self.add_notification(user.id, 'Second notice')
            db.session.commit()
            self.login_as(user.id)

        response = self.client.get('/notifications')
        dropdown = response.data.split(
            b'<main class="container py-4">', maxsplit=1
        )[0]
        view_all_link = re.search(
            rb'<a\s+class="notification-view-all[^"]*"[^>]*>',
            dropdown,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'data-has-more="false"', dropdown)
        self.assertIsNotNone(view_all_link)
        self.assertIn(b'hidden', view_all_link.group())
        self.assertIn(b'Clear all', dropdown)
        self.assertIn(b'fa-check me-1', dropdown)
        self.assertIn(b'</i>Read', dropdown)
        self.assertIn(b'fa-box-archive me-1', dropdown)
        self.assertIn(b'</i>Clear', dropdown)
        self.assertIn(b'Mark as read', response.data)

    def test_clear_all_button_is_shown_for_a_single_notification(self):
        with self.app.app_context():
            user = self.create_user('student')
            self.add_notification(user.id, 'Only notice')
            db.session.commit()
            self.login_as(user.id)

        response = self.client.get('/notifications')
        dropdown = response.data.split(
            b'<main class="container py-4">', maxsplit=1
        )[0]

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Clear all', dropdown)
        self.assertIn(b'Clear all', response.data)

    def test_notification_can_be_marked_read_then_archived(self):
        with self.app.app_context():
            user = self.create_user('student')
            notification = self.add_notification(user.id, 'Check-in recorded')
            db.session.commit()
            notification_id = notification.id
            self.login_as(user.id)

        read_response = self.client.post(
            f'/notifications/{notification_id}/read'
        )
        with self.app.app_context():
            stored = db.session.get(Notification, notification_id)
            self.assertEqual(stored.status, 'read')

        clear_response = self.client.post(
            f'/notifications/{notification_id}/clear'
        )
        with self.app.app_context():
            stored = db.session.get(Notification, notification_id)
            self.assertEqual(stored.status, 'cleared')

        inbox_response = self.client.get('/notifications')
        self.assertEqual(read_response.status_code, 302)
        self.assertEqual(clear_response.status_code, 302)
        self.assertNotIn(b'Check-in recorded', inbox_response.data)

    def test_users_cannot_change_another_users_notification(self):
        with self.app.app_context():
            owner = self.create_user('owner')
            other_user = self.create_user('other')
            notification = self.add_notification(owner.id, 'Owner only')
            db.session.commit()
            notification_id = notification.id
            self.login_as(other_user.id)

        response = self.client.post(
            f'/notifications/{notification_id}/clear'
        )
        with self.app.app_context():
            stored = db.session.get(Notification, notification_id)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(stored.status, 'unread')

    def test_dropdown_actions_return_to_attendance(self):
        with self.app.app_context():
            user = self.create_user('student')
            notification = self.add_notification(user.id, 'Check-in recorded')
            db.session.commit()
            notification_id = notification.id
            self.login_as(user.id)

        response = self.client.post(
            f'/notifications/{notification_id}/read',
            data={'return_to': 'attendance'},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/attendance')

    def test_mark_all_read_updates_only_the_current_users_unread_items(self):
        with self.app.app_context():
            user = self.create_user('student')
            other_user = self.create_user('other')
            self.add_notification(user.id, 'First')
            self.add_notification(user.id, 'Second')
            archived = self.add_notification(
                user.id, 'Archived', status='cleared'
            )
            other_notice = self.add_notification(other_user.id, 'Other')
            db.session.commit()
            archived_id = archived.id
            other_notice_id = other_notice.id
            self.login_as(user.id)

        response = self.client.post('/notifications/read-all')

        with self.app.app_context():
            statuses = {
                notification.title: notification.status
                for notification in Notification.query.all()
            }
            archived = db.session.get(Notification, archived_id)
            other_notice = db.session.get(Notification, other_notice_id)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(statuses['First'], 'read')
        self.assertEqual(statuses['Second'], 'read')
        self.assertEqual(archived.status, 'cleared')
        self.assertEqual(other_notice.status, 'unread')

    def test_clear_all_archives_only_current_users_notifications(self):
        with self.app.app_context():
            user = self.create_user('student')
            other_user = self.create_user('other')
            unread = self.add_notification(user.id, 'Unread')
            read = self.add_notification(user.id, 'Read', status='read')
            cleared = self.add_notification(
                user.id, 'Already cleared', status='cleared'
            )
            other_notice = self.add_notification(other_user.id, 'Other user')
            db.session.commit()
            unread_id = unread.id
            read_id = read.id
            cleared_id = cleared.id
            other_notice_id = other_notice.id
            self.login_as(user.id)

        response = self.client.post(
            '/notifications/clear-all',
            data={'return_to': 'attendance'},
        )

        with self.app.app_context():
            statuses = {
                notification_id: db.session.get(
                    Notification, notification_id
                ).status
                for notification_id in (
                    unread_id,
                    read_id,
                    cleared_id,
                    other_notice_id,
                )
            }

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/attendance')
        self.assertEqual(statuses[unread_id], 'cleared')
        self.assertEqual(statuses[read_id], 'cleared')
        self.assertEqual(statuses[cleared_id], 'cleared')
        self.assertEqual(statuses[other_notice_id], 'unread')

    def test_admin_broadcast_creates_per_user_records_for_active_accounts(self):
        with self.app.app_context():
            admin = self.create_user('admin', role='admin')
            student = self.create_user('student')
            self.create_user('inactive', is_active=False)
            db.session.commit()
            admin_id = admin.id
            student_id = student.id
            self.login_as(admin_id)

        response = self.client.post(
            '/notifications/broadcast',
            data={
                'title': 'Campus update',
                'message': 'The attendance terminal will be unavailable tonight.',
            },
        )

        with self.app.app_context():
            notices = Notification.query.filter_by(
                category='announcement'
            ).all()
            recipients = {notice.user_id for notice in notices}

        self.assertEqual(response.status_code, 302)
        self.assertEqual(recipients, {admin_id, student_id})
        self.assertTrue(all(notice.status == 'unread' for notice in notices))

    def test_non_admin_cannot_broadcast(self):
        with self.app.app_context():
            student = self.create_user('student')
            db.session.commit()
            self.login_as(student.id)

        response = self.client.post(
            '/notifications/broadcast',
            data={'title': 'Unauthorized', 'message': 'Should not be sent.'},
        )

        with self.app.app_context():
            count = Notification.query.count()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(count, 0)

    def test_successful_password_change_creates_security_notification(self):
        with self.app.app_context():
            user = self.create_user('student')
            db.session.commit()
            user_id = user.id
            self.login_as(user_id)

        response = self.client.post(
            '/change-password',
            data={
                'current_password': 'long-enough-password',
                'new_password': 'new-long-enough-password',
                'confirm_password': 'new-long-enough-password',
            },
        )

        with self.app.app_context():
            notification = Notification.query.filter_by(
                user_id=user_id,
                category='security',
            ).one()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(notification.title, 'Password changed')

    def test_successful_password_reset_creates_security_notification(self):
        with self.app.app_context():
            user = self.create_user('student')
            db.session.commit()
            user_id = user.id
            token = get_reset_serializer().dumps(
                user.email,
                salt='password-reset-salt',
            )

        response = self.client.post(
            f'/reset-password/{token}',
            data={
                'new_password': 'reset-long-enough-password',
                'confirm_password': 'reset-long-enough-password',
            },
        )

        with self.app.app_context():
            notification = Notification.query.filter_by(
                user_id=user_id,
                category='security',
            ).one()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(notification.title, 'Password reset completed')

    def test_successful_attendance_checkin_creates_user_notification(self):
        embedding = np.array([1.0, 0.0, 0.0], dtype=np.float32)
        with self.app.app_context():
            department = Department(name='Test Department')
            db.session.add(department)
            db.session.flush()
            course = Course(
                name='Test Course',
                course_type='Regular',
                department_id=department.id,
            )
            db.session.add(course)
            db.session.flush()
            user = self.create_user('student')
            student = Student(
                student_id=user.id,
                roll_no='TEST-001',
                admission_no='ADM-001',
                full_name='Test Student',
                gender='Other',
                dob=date(2000, 1, 1),
                course_id=course.id,
                session='2025-2026',
                mobile_no='9000000000',
                father_name='Parent One',
                mother_name='Parent Two',
                city='Test City',
                state='Test State',
                pin_code='201001',
                address='Test Address',
                last_qualification='School',
                encoding_path='student.npy',
            )
            db.session.add(student)
            db.session.commit()
            user_id = user.id
            np.save(
                Path(self.app.config['UPLOAD_FOLDER_ENCODINGS']) / 'student.npy',
                embedding,
            )
            self.login_as(user_id)

        global_frames[user_id] = np.zeros((80, 80, 3), dtype=np.uint8)
        settings = {
            'ai_threshold': 0.4,
            'cooldown_mins': 5,
            'shift_duration': 8.5,
        }
        with (
            patch('routes.main._consume_liveness_challenge', return_value=True),
            patch('routes.main.load_system_settings', return_value=settings),
            patch('routes.main.cv2.imwrite', return_value=True),
            patch(
                'routes.main.extract_face_encoding',
                return_value=embedding,
            ) as extract_encoding,
        ):
            response = self.client.post('/api/mark-attendance', json={})

        with self.app.app_context():
            notification = Notification.query.filter_by(
                user_id=user_id,
                category='attendance',
            ).one()
            attendance = AttendanceRecord.query.filter_by(
                user_id=user_id,
            ).one()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['status'], 'success')
        self.assertEqual(notification.title, 'Attendance check-in recorded')
        self.assertEqual(notification.status, 'unread')
        self.assertEqual(attendance.status, 'Punched In')
        extract_encoding.assert_called_once()


if __name__ == '__main__':
    unittest.main()

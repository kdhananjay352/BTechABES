# Purpose: Integration tests for attendance calendar, holiday, and leave routes in routes/main.py.

import unittest
from datetime import date, datetime
from pathlib import Path

from flask import Flask

from extensions import csrf, db, login_manager
from models import AttendanceNote, AttendanceRecord, Holiday, LeaveRequest, User
from rate_limiter import limiter
from routes.auth import auth_bp
from routes.main import main_bp


class AttendanceCalendarTests(unittest.TestCase):
    def setUp(self):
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

    def create_user(self, username, role):
        user = User(
            username=username,
            email=f'{username}@example.test',
            role=role,
            is_active=True,
        )
        user.set_password('long-enough-password')
        db.session.add(user)
        db.session.commit()
        return user

    def login_as(self, client, user_id):
        with client.session_transaction() as session:
            session['_user_id'] = str(user_id)
            session['_fresh'] = True

    def test_calendar_page_shows_admin_controls_only_to_admin(self):
        with self.app.app_context():
            admin = self.create_user('admin', 'admin')
            student = self.create_user('student', 'student')
            admin_id = admin.id
            student_id = student.id

        admin_client = self.app.test_client()
        self.login_as(admin_client, admin_id)
        admin_page = admin_client.get('/attendance-calendar')

        student_client = self.app.test_client()
        self.login_as(student_client, student_id)
        student_page = student_client.get('/attendance-calendar')

        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b'Add a campus holiday', admin_page.data)
        self.assertIn(b'Mark approved leave', admin_page.data)
        self.assertEqual(student_page.status_code, 200)
        self.assertIn(b'Request leave', student_page.data)
        self.assertNotIn(b'Add a campus holiday', student_page.data)
        self.assertNotIn(b'Mark approved leave', student_page.data)

    def test_admin_can_create_edit_and_delete_holiday_and_leave(self):
        with self.app.app_context():
            admin = self.create_user('admin', 'admin')
            student = self.create_user('student', 'student')
            admin_id = admin.id
            student_id = student.id
        self.login_as(self.client, admin_id)

        create_holiday = self.client.post(
            '/attendance-calendar/holidays/create',
            data={
                'name': 'Winter Break',
                'start_date': '2026-12-24',
                'end_date': '2026-12-25',
                'remarks': 'Campus closed',
            },
        )
        with self.app.app_context():
            holiday = Holiday.query.one()
            holiday_id = holiday.id
            self.assertEqual(holiday.created_by_id, admin_id)
            self.assertEqual(holiday.remarks, 'Campus closed')

        edit_holiday = self.client.post(
            f'/attendance-calendar/holidays/{holiday_id}/edit',
            data={
                'name': 'Updated Break',
                'start_date': '2026-12-26',
                'end_date': '2026-12-27',
                'remarks': 'Updated campus schedule',
            },
        )
        with self.app.app_context():
            holiday = db.session.get(Holiday, holiday_id)
            self.assertEqual(holiday.name, 'Updated Break')
            self.assertEqual(holiday.start_date, date(2026, 12, 26))

        delete_holiday = self.client.post(
            f'/attendance-calendar/holidays/{holiday_id}/delete'
        )
        with self.app.app_context():
            self.assertIsNone(db.session.get(Holiday, holiday_id))

        create_leave = self.client.post(
            '/attendance-calendar/leaves/create',
            data={
                'user_id': str(student_id),
                'reason': 'Medical leave',
                'start_date': '2026-12-28',
                'end_date': '2026-12-29',
                'remarks': 'Approved by administration',
            },
        )
        with self.app.app_context():
            leave_request = LeaveRequest.query.one()
            leave_id = leave_request.id
            self.assertEqual(leave_request.status, 'approved')
            self.assertEqual(leave_request.reviewed_by_id, admin_id)

        edit_leave = self.client.post(
            f'/attendance-calendar/leaves/{leave_id}/edit',
            data={
                'user_id': str(student_id),
                'reason': 'Updated medical leave',
                'start_date': '2026-12-30',
                'end_date': '2026-12-31',
                'remarks': 'Updated request note',
                'admin_remarks': 'Updated administrator note',
            },
        )
        with self.app.app_context():
            leave_request = db.session.get(LeaveRequest, leave_id)
            self.assertEqual(leave_request.reason, 'Updated medical leave')
            self.assertEqual(leave_request.start_date, date(2026, 12, 30))
            self.assertEqual(leave_request.admin_remarks, 'Updated administrator note')

        delete_leave = self.client.post(
            f'/attendance-calendar/leaves/{leave_id}/delete'
        )
        with self.app.app_context():
            self.assertIsNone(db.session.get(LeaveRequest, leave_id))

        for response in (
            create_holiday,
            edit_holiday,
            delete_holiday,
            create_leave,
            edit_leave,
            delete_leave,
        ):
            self.assertEqual(response.status_code, 302)

    def test_non_admin_cannot_create_holidays_or_review_leave(self):
        with self.app.app_context():
            student = self.create_user('student', 'student')
            leave_request = LeaveRequest(
                user_id=student.id,
                submitted_by_id=student.id,
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 20),
                reason='Personal leave',
                status='pending',
            )
            db.session.add(leave_request)
            db.session.commit()
            student_id = student.id
            leave_id = leave_request.id
        self.login_as(self.client, student_id)

        holiday_response = self.client.post(
            '/attendance-calendar/holidays/create',
            data={
                'name': 'Unauthorized',
                'start_date': '2026-12-20',
                'end_date': '2026-12-20',
            },
        )
        review_response = self.client.post(
            f'/attendance-calendar/leaves/{leave_id}/review',
            data={'decision': 'approved'},
        )

        with self.app.app_context():
            self.assertEqual(Holiday.query.count(), 0)
            leave_request = db.session.get(LeaveRequest, leave_id)

        self.assertEqual(holiday_response.status_code, 302)
        self.assertEqual(review_response.status_code, 302)
        self.assertEqual(leave_request.status, 'pending')

    def test_leave_approval_and_holiday_attendance_reporting_with_remarks(self):
        with self.app.app_context():
            admin = self.create_user('admin', 'admin')
            faculty = self.create_user('faculty', 'faculty')
            student = self.create_user('student', 'student')
            admin_id = admin.id
            faculty_id = faculty.id
            student_id = student.id

        faculty_client = self.app.test_client()
        self.login_as(faculty_client, faculty_id)
        request_response = faculty_client.post(
            '/attendance-calendar/leave-requests/create',
            data={
                'start_date': '2026-12-20',
                'end_date': '2026-12-21',
                'reason': 'Family emergency',
                'remarks': 'Please review',
            },
        )
        with self.app.app_context():
            leave_request = LeaveRequest.query.one()
            leave_id = leave_request.id
            self.assertEqual(leave_request.status, 'pending')

        admin_client = self.app.test_client()
        self.login_as(admin_client, admin_id)
        pending_report = admin_client.get(
            '/attendance-summary?date=2026-12-21&status=leave&search=faculty'
        )
        self.assertIn(
            b'No users match these filters for the selected date.',
            pending_report.data,
        )

        approval_response = admin_client.post(
            f'/attendance-calendar/leaves/{leave_id}/review',
            data={
                'decision': 'approved',
                'admin_remarks': 'Approved for the requested dates',
            },
        )
        with self.app.app_context():
            leave_request = db.session.get(LeaveRequest, leave_id)
            self.assertEqual(leave_request.status, 'approved')
            self.assertEqual(leave_request.reviewed_by_id, admin_id)

            holiday = Holiday(
                name='Campus Holiday',
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 20),
                remarks='Campus closed',
                created_by_id=admin_id,
            )
            attendance = AttendanceRecord(
                user_id=faculty_id,
                date=date(2026, 12, 20),
                time_in=datetime(2026, 12, 20, 9, 0),
                verification_method='Face AI',
            )
            db.session.add_all([holiday, attendance])
            db.session.commit()
            attendance_id = attendance.id

        leave_report = admin_client.get(
            '/attendance-summary?date=2026-12-21&status=leave&search=faculty'
        )
        holiday_report = admin_client.get(
            '/attendance-summary?date=2026-12-20&status=holiday&search=faculty'
        )
        present_report = admin_client.get(
            '/attendance-summary?date=2026-12-20&status=present&search=faculty'
        )
        self.assertIn(b'Leave', leave_report.data)
        self.assertIn(b'Holiday', holiday_report.data)
        self.assertIn(b'Present on holiday', present_report.data)
        self.assertIn(b'student', admin_client.get('/attendance-summary?date=2026-12-20').data)

        note_response = admin_client.post(
            f'/attendance/{attendance_id}/remarks',
            data={
                'remarks': 'Present for holiday support',
                'date': '2026-12-20',
                'search': 'faculty',
                'status': 'present',
                'course_id': 'all',
                'per_page': '10',
                'page': '1',
            },
        )
        with self.app.app_context():
            note = AttendanceNote.query.filter_by(
                attendance_record_id=attendance_id
            ).one()
            self.assertEqual(note.note, 'Present for holiday support')
        updated_report = admin_client.get(
            '/attendance-summary?date=2026-12-20&status=present&search=faculty'
        )

        self.assertEqual(request_response.status_code, 302)
        self.assertEqual(approval_response.status_code, 302)
        self.assertEqual(note_response.status_code, 302)
        self.assertIn(b'Present for holiday support', updated_report.data)


if __name__ == '__main__':
    unittest.main()

# Purpose: Tests multiple daily attendance punches and first-to-last punch duration calculation.

import os
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from flask import Flask

from extensions import csrf, db, login_manager
from models import AttendancePunch, AttendanceRecord, Course, Department, FacultyStaff, Student, User
from rate_limiter import limiter
from routes.main import global_frames, main_bp


class MultipleDailyPunchesTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='multi_punch_test_')
        self.faces_dir = os.path.join(self.tmpdir, 'faces')
        self.encodings_dir = os.path.join(self.tmpdir, 'encodings')
        os.makedirs(self.faces_dir, exist_ok=True)
        os.makedirs(self.encodings_dir, exist_ok=True)

        self.app = Flask(__name__, template_folder='../templates')
        self.app.config.update(
            SECRET_KEY='test-secret',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            WTF_CSRF_ENABLED=False,
            RATELIMIT_ENABLED=False,
            TESTING=True,
            UPLOAD_FOLDER_FACES=self.faces_dir,
            UPLOAD_FOLDER_ENCODINGS=self.encodings_dir,
        )
        db.init_app(self.app)
        login_manager.init_app(self.app)
        csrf.init_app(self.app)
        limiter.init_app(self.app)
        self.app.register_blueprint(main_bp)
        self.app.add_url_rule('/logout', endpoint='auth.logout', view_func=lambda: '')
        self.app.add_url_rule('/extend-session', endpoint='auth.extend_session', view_func=lambda: '')
        self.app.jinja_env.globals['current_year'] = 2026
        self.app.jinja_env.globals['csrf_token'] = lambda: 'test-token'

        self.embedding = np.ones(512, dtype=np.float32)
        self.embedding /= np.linalg.norm(self.embedding)
        np.save(Path(self.encodings_dir) / 'user.npy', self.embedding)

        with self.app.app_context():
            db.create_all()
            dept = Department(name='Computer Science')
            db.session.add(dept)
            db.session.flush()
            course = Course(name='B.Tech - CSE', course_type='Regular', department_id=dept.id)
            db.session.add(course)
            db.session.flush()

            student_user = User(username='stu1', email='stu1@test.edu', role='student')
            student_user.set_password('Password@123')
            db.session.add(student_user)
            db.session.flush()
            db.session.add(
                Student(
                    student_id=student_user.id,
                    roll_no='R001',
                    admission_no='A001',
                    full_name='Student One',
                    gender='Male',
                    dob=date(2004, 1, 1),
                    course_id=course.id,
                    session='2024-2028',
                    mobile_no='9876543210',
                    father_name='F',
                    mother_name='M',
                    city='City',
                    state='State',
                    pin_code='201009',
                    address='Addr',
                    last_qualification='12th',
                    encoding_path='user.npy',
                )
            )

            faculty_user = User(username='fac1', email='fac1@test.edu', role='faculty')
            faculty_user.set_password('Password@123')
            db.session.add(faculty_user)
            db.session.flush()
            db.session.add(
                FacultyStaff(
                    staff_id=faculty_user.id,
                    employee_id='E001',
                    full_name='Faculty One',
                    gender='Female',
                    dob=date(1990, 1, 1),
                    department_id=dept.id,
                    designation='Professor',
                    mobile_no='9876543211',
                    father_name='F',
                    mother_name='M',
                    city='City',
                    state='State',
                    pin_code='201009',
                    address='Addr',
                    qualification='PhD',
                    encoding_path='user.npy',
                )
            )
            db.session.commit()
            self.student_id = student_user.id
            self.faculty_id = faculty_user.id

        global_frames[self.student_id] = np.zeros((80, 80, 3), dtype=np.uint8)
        global_frames[self.faculty_id] = np.zeros((80, 80, 3), dtype=np.uint8)
        self.client = self.app.test_client()

    def tearDown(self):
        global_frames.pop(self.student_id, None)
        global_frames.pop(self.faculty_id, None)
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _login(self, user_id):
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(user_id)
            sess['_fresh'] = True

    def _punch_at(self, dt, confirm_early_out=False):
        settings = {
            'ai_threshold': 0.55,
            'liveness_threshold': 0.85,
            'cooldown_mins': 5,
            'shift_duration': 8.5,
        }

        class _FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return dt

        with (
            patch('routes.main._consume_liveness_challenge', return_value=True),
            patch('routes.main.load_system_settings', return_value=settings),
            patch('routes.main.cv2.imwrite', return_value=True),
            patch('routes.main.extract_face_encoding', return_value=self.embedding),
            patch('routes.main.datetime', _FixedDateTime),
        ):
            return self.client.post(
                '/api/mark-attendance',
                json={'confirm_early_out': confirm_early_out},
            )

    def test_student_can_punch_multiple_times_and_duration_is_first_to_last(self):
        self._login(self.student_id)
        today = date.today()
        t1 = datetime.combine(today, datetime.min.time()) + timedelta(hours=9)          # 09:00
        t2_too_soon = t1 + timedelta(minutes=2)                                          # 09:02 (cooldown)
        t2 = t1 + timedelta(hours=2, minutes=30)                                         # 11:30
        t3_too_soon = t2 + timedelta(minutes=1)                                          # 11:31 (cooldown from t2!)
        t3 = t1 + timedelta(hours=5, minutes=15)                                         # 14:15
        t4 = t1 + timedelta(hours=7, minutes=45)                                         # 16:45

        r1 = self._punch_at(t1)
        self.assertEqual(r1.json['status'], 'success')
        self.assertEqual(r1.json['punch_count'], 1)

        # Cooldown enforced from punch #1
        r_cool1 = self._punch_at(t2_too_soon)
        self.assertEqual(r_cool1.json['status'], 'warning')
        self.assertEqual(r_cool1.json['title'], 'Too Soon')

        r2 = self._punch_at(t2)
        self.assertEqual(r2.json['status'], 'success')
        self.assertEqual(r2.json['punch_count'], 2)
        self.assertAlmostEqual(r2.json['total_hours'], 2.5, places=2)

        # Cooldown enforced from punch #2 (not punch #1!)
        r_cool2 = self._punch_at(t3_too_soon)
        self.assertEqual(r_cool2.json['status'], 'warning')
        self.assertEqual(r_cool2.json['title'], 'Too Soon')

        r3 = self._punch_at(t3)
        self.assertEqual(r3.json['status'], 'success')
        self.assertEqual(r3.json['punch_count'], 3)
        self.assertAlmostEqual(r3.json['total_hours'], 5.25, places=2)

        r4 = self._punch_at(t4)
        self.assertEqual(r4.json['status'], 'success')
        self.assertEqual(r4.json['punch_count'], 4)
        self.assertAlmostEqual(r4.json['total_hours'], 7.75, places=2)

        with self.app.app_context():
            rec = AttendanceRecord.query.filter_by(user_id=self.student_id, date=today).one()
            self.assertEqual(rec.time_in, t1)
            self.assertEqual(rec.time_out, t4)
            self.assertAlmostEqual(rec.total_hours, 7.75, places=2)
            self.assertEqual(rec.status, 'Completed')
            punches = AttendancePunch.query.filter_by(attendance_record_id=rec.id).order_by(AttendancePunch.punch_order).all()
            self.assertEqual([p.punch_order for p in punches], [1, 2, 3, 4])
            self.assertEqual([p.punched_at for p in punches], [t1, t2, t3, t4])

        # Dashboard displays punch log & duration
        page = self.client.get('/attendance')
        html = page.get_data(as_text=True)
        self.assertIn("Today's Punch Log", html)
        self.assertIn('4 punches', html)
        self.assertIn('7 hrs 45 mins', html)

        # CSV export includes Punch Count and First/Last columns
        csv_resp = self.client.get(f'/attendance-summary/export?date={today.isoformat()}')
        csv_text = csv_resp.get_data(as_text=True)
        self.assertIn('First Punch (Time In)', csv_text)
        self.assertIn('Last Punch (Time Out)', csv_text)
        self.assertIn('Punch Count', csv_text)
        self.assertIn(',4,', csv_text)
        self.assertIn('7.75', csv_text)

    def test_legacy_record_without_punch_rows_backfills_and_allows_new_punch(self):
        self._login(self.student_id)
        today = date.today()
        t1 = datetime.combine(today, datetime.min.time()) + timedelta(hours=8, minutes=30)
        t2 = t1 + timedelta(hours=2)
        t3 = t1 + timedelta(hours=6)

        with self.app.app_context():
            db.session.add(
                AttendanceRecord(
                    user_id=self.student_id,
                    date=today,
                    time_in=t1,
                    time_out=t2,
                    total_hours=2.0,
                    status='Completed',
                )
            )
            db.session.commit()

        r3 = self._punch_at(t3)
        self.assertEqual(r3.json['status'], 'success')
        self.assertEqual(r3.json['punch_count'], 3)
        self.assertAlmostEqual(r3.json['total_hours'], 6.0, places=2)

        with self.app.app_context():
            rec = AttendanceRecord.query.filter_by(user_id=self.student_id, date=today).one()
            self.assertEqual(rec.time_in, t1)
            self.assertEqual(rec.time_out, t3)
            self.assertAlmostEqual(rec.total_hours, 6.0, places=2)
            self.assertEqual(AttendancePunch.query.filter_by(attendance_record_id=rec.id).count(), 3)

    def test_faculty_early_punch_requires_confirm_then_allows_later_punch(self):
        self._login(self.faculty_id)
        today = date.today()
        t1 = datetime.combine(today, datetime.min.time()) + timedelta(hours=9)
        t2 = t1 + timedelta(hours=3)
        t3 = t1 + timedelta(hours=9)

        self.assertEqual(self._punch_at(t1).json['status'], 'success')

        warn = self._punch_at(t2, confirm_early_out=False)
        self.assertEqual(warn.json['status'], 'confirm')
        self.assertEqual(warn.json['title'], 'Confirm Punch')

        ok2 = self._punch_at(t2, confirm_early_out=True)
        self.assertEqual(ok2.json['status'], 'success')
        self.assertEqual(ok2.json['punch_count'], 2)
        self.assertAlmostEqual(ok2.json['total_hours'], 3.0, places=2)

        ok3 = self._punch_at(t3, confirm_early_out=False)
        self.assertEqual(ok3.json['status'], 'success')
        self.assertEqual(ok3.json['punch_count'], 3)
        self.assertAlmostEqual(ok3.json['total_hours'], 9.0, places=2)


if __name__ == '__main__':
    unittest.main()

# Purpose: Template-rendering checks for templates/attendance.html.

import unittest
from types import SimpleNamespace

from flask import Flask, render_template


class AttendanceAdminTemplateTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder='../templates')
        self.app.config['SECRET_KEY'] = 'test-secret'

        endpoints = {
            'main.index': '/',
            'main.attendance': '/attendance',
            'main.attendance_calendar': '/attendance-calendar',
            'main.notifications': '/notifications',
            'main.attendance_summary': '/attendance-summary',
            'main.profile': '/profile',
            'main.change_password': '/change-password',
            'main.system_settings': '/settings',
            'main.video_feed': '/video-feed',
            'auth.logout': '/logout',
            'auth.extend_session': '/extend-session',
        }
        for endpoint, route in endpoints.items():
            self.app.add_url_rule(route, endpoint=endpoint, view_func=lambda: '')

        self.app.jinja_env.globals['current_user'] = SimpleNamespace(
            is_authenticated=False
        )
        self.app.jinja_env.globals['current_year'] = 2026
        self.app.jinja_env.globals['csrf_token'] = lambda: 'test-token'

    def test_admin_attendance_template_shows_campus_stats_and_face_guide(self):
        user = SimpleNamespace(
            role='admin',
            username='administrator',
            email='admin@example.test',
            student_profile=None,
            faculty_profile=None,
        )

        with self.app.test_request_context('/attendance'):
            rendered = render_template(
                'attendance.html',
                user=user,
                my_attendance=None,
                admin_stats={
                    'total_present': 4,
                    'students_present': 3,
                    'faculty_present': 1,
                },
                teacher_stats={},
                notification_unread_count=0,
            )

        self.assertIn('Campus Total:', rendered)
        self.assertIn('>4</span>', rendered)
        self.assertNotIn('Students Present:', rendered)
        self.assertIn('id="faceGuideOverlay"', rendered)
        self.assertIn('class="face-guide-overlay d-none"', rendered)
        self.assertIn('face-guide-frame', rendered)


if __name__ == '__main__':
    unittest.main()

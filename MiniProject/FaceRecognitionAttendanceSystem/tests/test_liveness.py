# Purpose: Tests liveness checks across routes/main.py and services/face_detection.py.

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from flask import Flask

from extensions import csrf, db, login_manager
from models import User
from rate_limiter import limiter
from routes.main import (
    global_frames,
    liveness_challenges,
    liveness_challenges_lock,
    main_bp,
)
from services.face_detection import (
    FaceLivenessError,
    estimate_face_yaw,
    extract_face_encoding,
)


class ActiveLivenessServiceTests(unittest.TestCase):
    def test_estimates_normalized_yaw_from_five_face_landmarks(self):
        face = SimpleNamespace(
            kps=np.array(
                [[40, 30], [60, 30], [54, 42], [43, 55], [58, 55]],
                dtype=np.float32,
            ),
            liveness=SimpleNamespace(status='ok', is_live=True, live_score=0.95),
        )
        face_app = SimpleNamespace(get=lambda _image: [face])

        with patch('services.face_detection.get_face_app', return_value=face_app):
            yaw = estimate_face_yaw(np.zeros((80, 80, 3), dtype=np.uint8))

        self.assertAlmostEqual(yaw, 0.2)

    def test_does_not_estimate_yaw_when_not_exactly_one_face_is_detected(self):
        face_app = SimpleNamespace(get=lambda _image: [])

        with patch('services.face_detection.get_face_app', return_value=face_app):
            yaw = estimate_face_yaw(np.zeros((80, 80, 3), dtype=np.uint8))

        self.assertIsNone(yaw)

    def test_rejects_face_when_insightface_classifies_it_as_fake(self):
        face = SimpleNamespace(
            kps=np.zeros((5, 2), dtype=np.float32),
            liveness=SimpleNamespace(status='ok', is_live=False, live_score=0.2),
        )
        face_app = SimpleNamespace(get=lambda _image: [face])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(FaceLivenessError),
        ):
            estimate_face_yaw(np.zeros((80, 80, 3), dtype=np.uint8))

    def test_attendance_encoding_requires_live_result_but_enrollment_does_not(self):
        live_image = np.zeros((80, 80, 3), dtype=np.uint8)
        fake_face = SimpleNamespace(
            embedding=np.ones(4, dtype=np.float32),
            liveness=SimpleNamespace(status='ok', is_live=False, live_score=0.2),
        )
        face_app = SimpleNamespace(get=lambda _image: [fake_face])

        with (
            patch('services.face_detection.os.path.exists', return_value=True),
            patch('services.face_detection.cv2.imread', return_value=live_image),
            patch('services.face_detection.get_face_app', return_value=face_app),
        ):
            with self.assertRaises(FaceLivenessError):
                extract_face_encoding('capture.jpg', require_liveness=True)
            embedding = extract_face_encoding('enrollment.jpg')

        np.testing.assert_array_equal(embedding, fake_face.embedding)


class ActiveLivenessRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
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
        self.app.register_blueprint(main_bp)

        with self.app.app_context():
            db.create_all()
            user = User(
                username='student',
                email='student@example.test',
                role='student',
            )
            user.set_password('long-enough-password')
            db.session.add(user)
            db.session.commit()
            self.user_id = user.id

        global_frames[self.user_id] = np.zeros((80, 80, 3), dtype=np.uint8)
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session['_user_id'] = str(self.user_id)
            session['_fresh'] = True

    def tearDown(self):
        global_frames.pop(self.user_id, None)
        with liveness_challenges_lock:
            challenge_ids = [
                challenge_id
                for challenge_id, challenge in liveness_challenges.items()
                if challenge.get('user_id') == self.user_id
            ]
            for challenge_id in challenge_ids:
                liveness_challenges.pop(challenge_id, None)
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def test_attendance_is_rejected_without_completed_liveness_challenge(self):
        response = self.client.post('/api/mark-attendance', json={})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json['title'], 'Liveness Check Required')

    def test_challenge_cannot_start_without_an_active_camera(self):
        global_frames.pop(self.user_id)

        response = self.client.post('/api/liveness-challenge', json={})

        self.assertEqual(response.status_code, 503)
        self.assertIn('Camera is offline', response.json['message'])

    def test_challenge_requires_requested_turn_and_return_to_baseline(self):
        with (
            patch('routes.main.secrets.choice', return_value='left'),
            patch(
                'routes.main.estimate_face_yaw',
                side_effect=[0.0, 0.2, -0.2, 0.02],
            ),
        ):
            challenge_response = self.client.post(
                '/api/liveness-challenge', json={}
            )
            self.assertEqual(challenge_response.status_code, 200)
            challenge_id = challenge_response.json['challenge_id']

            baseline_response = self.client.post(
                '/api/liveness-step',
                json={'challenge_id': challenge_id, 'step': 'baseline'},
            )
            self.assertEqual(baseline_response.json['status'], 'success')

            wrong_turn_response = self.client.post(
                '/api/liveness-step',
                json={'challenge_id': challenge_id, 'step': 'turn'},
            )
            self.assertEqual(wrong_turn_response.json['status'], 'retry')

            turn_response = self.client.post(
                '/api/liveness-step',
                json={'challenge_id': challenge_id, 'step': 'turn'},
            )
            self.assertEqual(turn_response.json['status'], 'success')

            center_response = self.client.post(
                '/api/liveness-step',
                json={'challenge_id': challenge_id, 'step': 'center'},
            )
            self.assertEqual(center_response.json['status'], 'success')

            attendance_response = self.client.post(
                '/api/mark-attendance',
                json={'liveness_challenge_id': challenge_id},
            )
            self.assertEqual(attendance_response.status_code, 403)
            self.assertIn('profile is incomplete', attendance_response.json['message'])

            replay_response = self.client.post(
                '/api/mark-attendance',
                json={'liveness_challenge_id': challenge_id},
            )

        self.assertEqual(replay_response.status_code, 403)
        self.assertEqual(replay_response.json['title'], 'Liveness Check Required')

    def test_passive_liveness_failure_invalidates_the_challenge(self):
        with (
            patch('routes.main.secrets.choice', return_value='left'),
            patch(
                'routes.main.estimate_face_yaw',
                side_effect=FaceLivenessError('not live'),
            ),
        ):
            challenge_response = self.client.post(
                '/api/liveness-challenge', json={}
            )
            challenge_id = challenge_response.json['challenge_id']

            response = self.client.post(
                '/api/liveness-step',
                json={'challenge_id': challenge_id, 'step': 'baseline'},
            )
            retry_response = self.client.post(
                '/api/liveness-step',
                json={'challenge_id': challenge_id, 'step': 'baseline'},
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json['title'], 'Liveness Check Failed')
        self.assertEqual(retry_response.status_code, 403)

    def test_right_edge_challenge_requires_positive_yaw_delta(self):
        with (
            patch('routes.main.secrets.choice', return_value='right'),
            patch(
                'routes.main.estimate_face_yaw',
                side_effect=[0.0, 0.2, 0.02],
            ),
        ):
            challenge_response = self.client.post(
                '/api/liveness-challenge', json={}
            )
            challenge_id = challenge_response.json['challenge_id']

            for step in ('baseline', 'turn', 'center'):
                response = self.client.post(
                    '/api/liveness-step',
                    json={'challenge_id': challenge_id, 'step': step},
                )
                self.assertEqual(response.json['status'], 'success')


if __name__ == '__main__':
    unittest.main()

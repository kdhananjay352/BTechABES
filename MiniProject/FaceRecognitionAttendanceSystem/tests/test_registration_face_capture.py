# Purpose: Tests multi-angle live human face registration across services/face_detection.py, routes/auth.py, and templates/register.html.

import io
import os
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from flask import Flask, render_template

from extensions import csrf, db, login_manager
from models import Course, Department, Student, User
from rate_limiter import limiter
from routes.auth import (
    auth_bp,
    registration_face_sessions,
    registration_face_sessions_lock,
)
from services.face_detection import (
    FaceLivenessError,
    HumanFaceValidationError,
    REQUIRED_REGISTRATION_ANGLES,
    analyze_human_face,
    compare_encodings,
    compute_average_embedding,
    evaluate_registration_angle,
)


def _make_sharp_frame(width=640, height=480, base_value=120, seed=0):
    """Generate a textured BGR image with realistic brightness and high Laplacian sharpness."""
    rng = np.random.default_rng(seed)
    noise = rng.integers(-35, 36, size=(height, width, 3), dtype=np.int16)
    img = np.clip(base_value + noise, 0, 255).astype(np.uint8)
    return img


def _encode_jpeg_bytes(seed=0):
    frame = _make_sharp_frame(seed=seed)
    ok, buf = cv2.imencode('.jpg', frame)
    assert ok
    return buf.tobytes()


def _make_face(
    *,
    det_score=0.92,
    bbox=(180, 90, 440, 390),
    kps=None,
    is_live=True,
    live_score=0.96,
    embedding=None,
    with_liveness=True,
):
    if kps is None:
        # Realistic frontal 5-point landmarks inside bbox
        kps = np.array(
            [
                [260, 200],  # left eye
                [360, 200],  # right eye (eye_dist = 100)
                [310, 260],  # nose (yaw = 0.0, pitch = 60/105 ≈ 0.571)
                [275, 305],  # left mouth
                [345, 305],  # right mouth
            ],
            dtype=np.float32,
        )
    if embedding is None:
        vec = np.zeros(512, dtype=np.float32)
        vec[0] = 1.0
        vec[1] = 0.25
        embedding = vec
    liveness = (
        SimpleNamespace(status='ok', is_live=is_live, live_score=live_score)
        if with_liveness
        else None
    )
    return SimpleNamespace(
        det_score=det_score,
        bbox=np.array(bbox, dtype=np.float32),
        kps=np.asarray(kps, dtype=np.float32),
        embedding=np.asarray(embedding, dtype=np.float32),
        liveness=liveness,
    )


class HumanFaceValidationServiceTests(unittest.TestCase):
    def test_accepts_valid_live_human_face_and_returns_pose_and_embedding(self):
        frame = _make_sharp_frame(seed=1)
        face = _make_face()
        face_app = SimpleNamespace(get=lambda _img: [face])

        with patch('services.face_detection.get_face_app', return_value=face_app):
            result = analyze_human_face(frame, require_liveness=True)

        self.assertAlmostEqual(result['yaw'], 0.0, places=3)
        self.assertAlmostEqual(result['pitch'], 60.0 / 105.0, places=3)
        self.assertAlmostEqual(result['det_score'], 0.92, places=3)
        self.assertAlmostEqual(result['live_score'], 0.96, places=3)
        self.assertEqual(result['embedding'].shape, (512,))
        self.assertAlmostEqual(float(np.linalg.norm(result['embedding'])), 1.0, places=4)

    def test_rejects_empty_scene_or_non_human_object(self):
        frame = _make_sharp_frame(seed=2)
        face_app = SimpleNamespace(get=lambda _img: [])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_rejects_multiple_faces(self):
        frame = _make_sharp_frame(seed=3)
        face_app = SimpleNamespace(get=lambda _img: [_make_face(), _make_face()])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_rejects_low_confidence_detection(self):
        frame = _make_sharp_frame(seed=4)
        face = _make_face(det_score=0.40)
        face_app = SimpleNamespace(get=lambda _img: [face])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_rejects_invalid_human_landmark_geometry(self):
        frame = _make_sharp_frame(seed=5)
        # Upside-down / malformed landmarks (mouth above eyes)
        bad_kps = np.array(
            [
                [260, 300],
                [360, 300],
                [310, 260],
                [275, 200],
                [345, 200],
            ],
            dtype=np.float32,
        )
        face = _make_face(kps=bad_kps)
        face_app = SimpleNamespace(get=lambda _img: [face])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_rejects_tiny_face_box(self):
        frame = _make_sharp_frame(seed=6)
        face = _make_face(bbox=(100, 100, 150, 150))
        face_app = SimpleNamespace(get=lambda _img: [face])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_rejects_dark_and_blurry_frames(self):
        dark_frame = np.full((480, 640, 3), 10, dtype=np.uint8)
        flat_frame = np.full((480, 640, 3), 130, dtype=np.uint8)
        face_app = SimpleNamespace(get=lambda _img: [_make_face()])

        with patch('services.face_detection.get_face_app', return_value=face_app):
            with self.assertRaises(HumanFaceValidationError):
                analyze_human_face(dark_frame, require_liveness=True)
            with self.assertRaises(HumanFaceValidationError):
                analyze_human_face(flat_frame, require_liveness=True)

    def test_rejects_spoofed_non_live_face(self):
        frame = _make_sharp_frame(seed=7)
        face = _make_face(is_live=False, live_score=0.12)
        face_app = SimpleNamespace(get=lambda _img: [face])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(FaceLivenessError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_evaluates_all_five_registration_angles(self):
        baseline = {'yaw': 0.0, 'pitch': 0.57}

        self.assertTrue(evaluate_registration_angle('front', 0.02, 0.57)[0])
        self.assertFalse(evaluate_registration_angle('front', 0.40, 0.57)[0])

        self.assertTrue(evaluate_registration_angle('left', -0.22, 0.57, baseline)[0])
        self.assertFalse(evaluate_registration_angle('left', 0.22, 0.57, baseline)[0])

        self.assertTrue(evaluate_registration_angle('right', 0.22, 0.57, baseline)[0])
        self.assertFalse(evaluate_registration_angle('right', -0.22, 0.57, baseline)[0])

        self.assertTrue(evaluate_registration_angle('up', 0.01, 0.44, baseline)[0])
        self.assertFalse(evaluate_registration_angle('up', 0.01, 0.65, baseline)[0])

        self.assertTrue(evaluate_registration_angle('down', 0.01, 0.70, baseline)[0])
        self.assertFalse(evaluate_registration_angle('down', 0.01, 0.45, baseline)[0])

    def test_compute_average_embedding_stays_normalized_and_compatible(self):
        v1 = np.zeros(512, dtype=np.float32)
        v1[0] = 2.0
        v2 = np.zeros(512, dtype=np.float32)
        v2[0] = 0.9
        v2[1] = 0.1

        avg = compute_average_embedding([v1, v2])
        self.assertEqual(avg.shape, (512,))
        self.assertAlmostEqual(float(np.linalg.norm(avg)), 1.0, places=4)
        is_match, sim = compare_encodings(avg, v1 / np.linalg.norm(v1), threshold=0.4)
        self.assertTrue(is_match)
        self.assertGreater(sim, 0.95)


class RegistrationFaceCaptureRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='reg_face_test_')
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
            ALLOWED_EXTENSIONS={'png', 'jpg', 'jpeg'},
        )
        db.init_app(self.app)
        login_manager.init_app(self.app)
        csrf.init_app(self.app)
        limiter.init_app(self.app)
        self.app.register_blueprint(auth_bp)

        # Dummy main endpoints required by base.html
        self.app.add_url_rule('/', endpoint='main.index', view_func=lambda: '')
        self.app.add_url_rule('/attendance', endpoint='main.attendance', view_func=lambda: '')

        self.app.jinja_env.globals['current_year'] = 2026
        self.app.jinja_env.globals['csrf_token'] = lambda: 'test-token'

        with self.app.app_context():
            db.create_all()
            dept = Department(name='Computer Science')
            db.session.add(dept)
            db.session.flush()
            course = Course(name='B.Tech - CSE', course_type='Regular', department_id=dept.id)
            db.session.add(course)
            db.session.commit()
            self.course_id = course.id

        self.client = self.app.test_client()

    def tearDown(self):
        with registration_face_sessions_lock:
            registration_face_sessions.clear()
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _base_form_data(self):
        dob = (date.today() - timedelta(days=20 * 365)).isoformat()
        return {
            'role': 'student',
            'username': 'alice_live',
            'email': 'alice@abes.ac.in',
            'password': 'Password@123',
            'confirm_password': 'Password@123',
            'full_name': 'Alice Sharma',
            'gender': 'Female',
            'dob': dob,
            'mobile_no': '9876543210',
            'father_name': 'Raj Sharma',
            'mother_name': 'Sunita Sharma',
            'city': 'Ghaziabad',
            'state': 'Uttar Pradesh',
            'pincode': '201009',
            'address': '123 Campus Road',
            'roll_no': 'ST-2026-001',
            'admission_no': 'ADM-2026-001',
            'course_id': str(self.course_id),
            'session': '2025-2029',
            'student_qualification': '10+2',
        }

    def _pose_analysis(self, yaw, pitch, seed_vec=0.0):
        emb = np.zeros(512, dtype=np.float32)
        emb[0] = 1.0
        emb[1] = seed_vec
        emb /= np.linalg.norm(emb)
        return {
            'embedding': emb,
            'yaw': yaw,
            'pitch': pitch,
            'det_score': 0.94,
            'live_score': 0.97,
            'bbox': [100, 100, 350, 380],
        }

    def test_register_page_renders_live_multi_angle_ui_without_file_upload(self):
        response = self.client.get('/register')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('Live Multi-Angle Human Face Capture', html)
        self.assertIn('id="regCameraVideo"', html)
        for angle in REQUIRED_REGISTRATION_ANGLES:
            self.assertIn(f'id="angle-card-{angle}"', html)
        self.assertNotIn('id="face_image"', html)

    def test_capture_rejected_without_active_session(self):
        response = self.client.post(
            '/register/face-capture',
            data={'angle': 'front', 'frame': (io.BytesIO(_encode_jpeg_bytes(1)), 'front.jpg')},
            content_type='multipart/form-data',
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json['reason'], 'session_expired')

    def test_post_register_rejects_static_upload_without_completed_live_session(self):
        form = self._base_form_data()
        form['face_image'] = (io.BytesIO(_encode_jpeg_bytes(1)), 'photo.jpg')
        response = self.client.post('/register', data=form, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 302)
        self.assertIn('step=4', response.headers['Location'])

        with self.app.app_context():
            self.assertIsNone(User.query.filter_by(username='alice_live').first())

    def test_capture_rejects_spoofed_frame_and_different_person(self):
        self.client.post('/register/face-session')

        # 1. Spoofed / non-live frame rejected with 403
        with patch('routes.auth.analyze_human_face', side_effect=FaceLivenessError('fake')):
            spoof_resp = self.client.post(
                '/register/face-capture',
                data={'angle': 'front', 'frame': (io.BytesIO(_encode_jpeg_bytes(10)), 'front.jpg')},
                content_type='multipart/form-data',
            )
        self.assertEqual(spoof_resp.status_code, 403)
        self.assertEqual(spoof_resp.json['reason'], 'liveness')

        # 2. Capture valid front
        with patch(
            'routes.auth.analyze_human_face',
            return_value=self._pose_analysis(yaw=0.0, pitch=0.57, seed_vec=0.0),
        ):
            front_resp = self.client.post(
                '/register/face-capture',
                data={'angle': 'front', 'frame': (io.BytesIO(_encode_jpeg_bytes(11)), 'front.jpg')},
                content_type='multipart/form-data',
            )
        self.assertEqual(front_resp.json['status'], 'success')
        self.assertEqual(front_resp.json['next_angle'], 'left')

        # 3. Reject duplicate identical frame bytes
        dup_resp = self.client.post(
            '/register/face-capture',
            data={'angle': 'left', 'frame': (io.BytesIO(_encode_jpeg_bytes(11)), 'left.jpg')},
            content_type='multipart/form-data',
        )
        self.assertEqual(dup_resp.json['status'], 'retry')
        self.assertEqual(dup_resp.json['reason'], 'duplicate_frame')

        # 4. Reject orthogonal embedding (different person)
        other_emb = np.zeros(512, dtype=np.float32)
        other_emb[10] = 1.0
        with patch(
            'routes.auth.analyze_human_face',
            return_value={
                'embedding': other_emb,
                'yaw': -0.22,
                'pitch': 0.57,
                'det_score': 0.94,
                'live_score': 0.96,
                'bbox': [100, 100, 350, 380],
            },
        ):
            mismatch_resp = self.client.post(
                '/register/face-capture',
                data={'angle': 'left', 'frame': (io.BytesIO(_encode_jpeg_bytes(12)), 'left.jpg')},
                content_type='multipart/form-data',
            )
        self.assertEqual(mismatch_resp.json['status'], 'retry')
        self.assertEqual(mismatch_resp.json['reason'], 'identity_mismatch')

    def test_full_five_angle_capture_and_registration_creates_user_and_averaged_embedding(self):
        start_resp = self.client.post('/register/face-session')
        self.assertEqual(start_resp.status_code, 200)

        angle_poses = [
            ('front', 0.00, 0.57, 21),
            ('left', -0.22, 0.57, 22),
            ('right', 0.22, 0.57, 23),
            ('up', 0.01, 0.44, 24),
            ('down', -0.01, 0.70, 25),
        ]

        for idx, (angle, yaw, pitch, seed) in enumerate(angle_poses):
            with patch(
                'routes.auth.analyze_human_face',
                return_value=self._pose_analysis(yaw=yaw, pitch=pitch, seed_vec=0.05 * idx),
            ):
                resp = self.client.post(
                    '/register/face-capture',
                    data={'angle': angle, 'frame': (io.BytesIO(_encode_jpeg_bytes(seed)), f'{angle}.jpg')},
                    content_type='multipart/form-data',
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json['status'], 'success')

            # Preview endpoint works for captured angle
            preview_resp = self.client.get(f'/register/face-preview/{angle}')
            self.assertEqual(preview_resp.status_code, 200)
            self.assertEqual(preview_resp.mimetype, 'image/jpeg')

        # Submit registration
        reg_resp = self.client.post(
            '/register',
            data=self._base_form_data(),
            content_type='multipart/form-data',
        )
        self.assertEqual(reg_resp.status_code, 302)
        self.assertIn('/login', reg_resp.headers['Location'])

        with self.app.app_context():
            user = User.query.filter_by(username='alice_live').first()
            self.assertIsNotNone(user)
            student = Student.query.filter_by(student_id=user.id).first()
            self.assertIsNotNone(student)
            self.assertTrue(os.path.exists(student.photo_path))
            self.assertTrue(os.path.exists(student.encoding_path))

            saved_vec = np.load(student.encoding_path)
            self.assertEqual(saved_vec.shape, (512,))
            self.assertAlmostEqual(float(np.linalg.norm(saved_vec)), 1.0, places=4)

            for angle in REQUIRED_REGISTRATION_ANGLES:
                angle_file = os.path.join(self.faces_dir, 'angles', 'alice_live', f'{angle}.jpg')
                self.assertTrue(os.path.exists(angle_file))

        # Session was cleared after registration commit
        self.assertEqual(self.client.get('/register/face-preview/front').status_code, 404)


if __name__ == '__main__':
    unittest.main()

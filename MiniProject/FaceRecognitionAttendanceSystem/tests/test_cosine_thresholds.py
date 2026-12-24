# Purpose: Tests cosine similarity threshold behavior, benchmark math, and human-face geometry guards.

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from flask import Flask

from benchmark_thresholds import analyze_thresholds
from extensions import db
from models import SystemSetting
from routes.main import DEFAULT_SYSTEM_SETTINGS, THRESHOLD_SETTING_KEYS, load_system_settings
from services.face_detection import (
    FaceLivenessError,
    HumanFaceValidationError,
    analyze_human_face,
    compare_encodings,
)


def _sharp_frame(width=640, height=480, seed=7):
    rng = np.random.default_rng(seed)
    noise = rng.integers(-35, 36, size=(height, width, 3), dtype=np.int16)
    return np.clip(120 + noise, 0, 255).astype(np.uint8)


def _unit_vec_at_angle(theta: float, dim: int = 512) -> np.ndarray:
    vec = np.zeros(dim, dtype=np.float32)
    vec[0] = np.cos(theta)
    vec[1] = np.sin(theta)
    return vec


class CosineSimilarityThresholdTests(unittest.TestCase):
    def test_threshold_sweep_matches_exact_cosine_boundary(self):
        base = _unit_vec_at_angle(0.0)
        for target_sim in (0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95, 1.00):
            candidate = _unit_vec_at_angle(float(np.arccos(target_sim)))
            matched_at_exact, sim = compare_encodings(base, candidate, threshold=target_sim - 1e-5)
            rejected_above, _ = compare_encodings(base, candidate, threshold=min(1.0, target_sim + 0.01))

            self.assertAlmostEqual(sim, target_sim, places=4)
            self.assertTrue(matched_at_exact)
            if target_sim < 1.0:
                self.assertFalse(rejected_above)

    def test_cosine_similarity_is_invariant_to_embedding_scale(self):
        a = _unit_vec_at_angle(0.2) * 18.5
        b = _unit_vec_at_angle(0.2) * 27.3
        is_match, sim = compare_encodings(a, b, threshold=0.9999)
        self.assertTrue(is_match)
        self.assertAlmostEqual(sim, 1.0, places=5)

    def test_handles_none_and_zero_vectors_without_error(self):
        vec = _unit_vec_at_angle(0.0)
        self.assertEqual(compare_encodings(None, vec, threshold=0.4), (False, 0.0))
        self.assertEqual(compare_encodings(vec, None, threshold=0.4), (False, 0.0))
        self.assertEqual(compare_encodings(np.zeros(512), vec, threshold=0.4), (False, 0.0))

    def test_benchmark_detects_clusters_and_cross_cluster_max(self):
        # Two embeddings of person A (sim ~0.85) and two orthogonal distinct embeddings B, C
        b = np.zeros(512, dtype=np.float32)
        b[2] = 1.0
        c = np.zeros(512, dtype=np.float32)
        c[3] = 1.0
        matrix = np.stack([
            _unit_vec_at_angle(0.0),
            _unit_vec_at_angle(float(np.arccos(0.85))),
            b,
            c,
        ], axis=0).astype(np.float64)
        names = ['a1.npy', 'a2.npy', 'b.npy', 'c.npy']

        report = analyze_thresholds(
            names,
            matrix,
            thresholds=(0.40, 0.60, 0.80, 0.90),
            cluster_threshold=0.35,
        )
        self.assertEqual(report['total_pairs'], 6)
        self.assertEqual(len(report['clusters']), 1)
        self.assertEqual(sorted(report['clusters'][0]), ['a1.npy', 'a2.npy'])
        by_t = {row['threshold']: row for row in report['sweep']}
        self.assertEqual(by_t[0.80]['all_hits'], 1)
        self.assertEqual(by_t[0.90]['all_hits'], 0)
        self.assertAlmostEqual(report['cross_stats']['max'], 0.0, places=5)

    def test_load_system_settings_clamps_out_of_range_ai_threshold(self):
        app = Flask(__name__)
        app.config.update(
            SECRET_KEY='test-secret',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(app)
        with app.app_context():
            db.create_all()
            setting = SystemSetting(key='ai_threshold', value='1.25')
            db.session.add(setting)
            db.session.commit()
            self.assertEqual(
                load_system_settings()['ai_threshold'],
                DEFAULT_SYSTEM_SETTINGS['ai_threshold'],
            )
            setting.value = '-0.1'
            db.session.commit()
            self.assertEqual(
                load_system_settings()['ai_threshold'],
                DEFAULT_SYSTEM_SETTINGS['ai_threshold'],
            )
            setting.value = '1.0'
            db.session.commit()
            self.assertEqual(load_system_settings()['ai_threshold'], 1.0)
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def test_all_four_ai_thresholds_are_configurable_and_clamped(self):
        app = Flask(__name__)
        app.config.update(
            SECRET_KEY='test-secret',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(app)
        with app.app_context():
            db.create_all()
            for key in THRESHOLD_SETTING_KEYS:
                db.session.add(SystemSetting(key=key, value='1.5'))
            db.session.commit()
            loaded = load_system_settings()
            for key in THRESHOLD_SETTING_KEYS:
                self.assertEqual(loaded[key], DEFAULT_SYSTEM_SETTINGS[key])

            # Valid custom admin values
            custom = {
                'ai_threshold': 0.62,
                'same_person_angle_threshold': 0.54,
                'liveness_threshold': 0.90,
                'min_human_det_score': 0.72,
            }
            for key, val in custom.items():
                row = SystemSetting.query.filter_by(key=key).one()
                row.value = str(val)
            db.session.commit()
            loaded = load_system_settings()
            for key, val in custom.items():
                self.assertAlmostEqual(loaded[key], val, places=4)
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def test_dynamic_liveness_and_det_score_overrides_are_enforced(self):
        frame = _sharp_frame()
        face = SimpleNamespace(
            det_score=0.72,
            bbox=np.array([180, 90, 440, 390], dtype=np.float32),
            kps=np.array(
                [[260, 200], [360, 200], [310, 260], [275, 305], [345, 305]],
                dtype=np.float32,
            ),
            embedding=_unit_vec_at_angle(0.1),
            liveness=SimpleNamespace(status='ok', is_live=True, live_score=0.88),
        )
        face_app = SimpleNamespace(get=lambda _img: [face])

        with patch('services.face_detection.get_face_app', return_value=face_app):
            # Passes with default higher thresholds (0.68 det, 0.85 liveness)
            result = analyze_human_face(frame, require_liveness=True)
            self.assertAlmostEqual(result['det_score'], 0.72, places=3)

            # Fails when admin raises liveness_threshold to 0.95
            with self.assertRaises(FaceLivenessError):
                analyze_human_face(frame, require_liveness=True, liveness_threshold=0.95)

            # Fails when admin raises min_det_score to 0.80
            with self.assertRaises(HumanFaceValidationError):
                analyze_human_face(frame, require_liveness=True, min_det_score=0.80)


class ExtraHumanFaceGeometryTests(unittest.TestCase):
    def _base_face(self, **overrides):
        params = {
            'det_score': 0.92,
            'bbox': np.array([180, 90, 440, 390], dtype=np.float32),
            'kps': np.array(
                [
                    [260, 200],
                    [360, 200],
                    [310, 260],
                    [275, 305],
                    [345, 305],
                ],
                dtype=np.float32,
            ),
            'embedding': _unit_vec_at_angle(0.1),
            'liveness': SimpleNamespace(status='ok', is_live=True, live_score=0.95),
        }
        params.update(overrides)
        return SimpleNamespace(**params)

    def test_rejects_non_human_bbox_aspect_ratio(self):
        frame = _sharp_frame()
        wide_face = self._base_face(bbox=np.array([40, 180, 600, 320], dtype=np.float32))
        face_app = SimpleNamespace(get=lambda _img: [wide_face])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_rejects_reversed_eye_landmarks(self):
        frame = _sharp_frame()
        flipped_eyes = np.array(
            [
                [360, 200],
                [260, 200],
                [310, 260],
                [275, 305],
                [345, 305],
            ],
            dtype=np.float32,
        )
        face_app = SimpleNamespace(get=lambda _img: [self._base_face(kps=flipped_eyes)])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)

    def test_rejects_implausible_mouth_width(self):
        frame = _sharp_frame()
        tiny_mouth = np.array(
            [
                [260, 200],
                [360, 200],
                [310, 260],
                [305, 305],
                [315, 305],
            ],
            dtype=np.float32,
        )
        face_app = SimpleNamespace(get=lambda _img: [self._base_face(kps=tiny_mouth)])

        with (
            patch('services.face_detection.get_face_app', return_value=face_app),
            self.assertRaises(HumanFaceValidationError),
        ):
            analyze_human_face(frame, require_liveness=True)


if __name__ == '__main__':
    unittest.main()

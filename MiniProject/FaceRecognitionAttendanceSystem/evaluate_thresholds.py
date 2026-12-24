"""Evaluate face-recognition cosine similarity and registration thresholds.

Examples:
    # 1. Fast impostor-pair analysis across all saved .npy embeddings (no model load needed)
    python evaluate_thresholds.py

    # 2. Custom threshold sweep
    python evaluate_thresholds.py --thresholds 0.30 0.35 0.40 0.45 0.50 0.55 0.60 0.65 0.70

    # 3. Evaluate genuine vs. impostor scores for a single probe image against saved encodings
    python evaluate_thresholds.py --mode compare --probe path/to/selfie.jpg --expected-user ashok

    # 4. Inspect quality, liveness, pose, and same-person similarity of a user's 5 angle captures
    python evaluate_thresholds.py --mode angles --angles-dir static/uploads/faces/angles/alice
"""

import argparse
from pathlib import Path
import sys
import warnings

import numpy as np

# Suppress known scikit-image 0.26 deprecation warning raised inside InsightFace 2.1.
warnings.filterwarnings(
    'ignore',
    message=r'.*`estimate` is deprecated.*SimilarityTransform\.from_estimate.*',
    category=FutureWarning,
    module=r'insightface\.utils\.face_align',
)


DEFAULT_THRESHOLDS = (0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80)


def load_normalized_encodings(encodings_dir: Path):
    """Load and L2-normalize all valid 1D .npy embeddings from encodings_dir."""
    names = []
    vectors = []
    skipped = 0

    for npy_path in sorted(encodings_dir.glob('*.npy')):
        vec = np.load(npy_path).astype(np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if vec.size == 0 or not np.isfinite(vec).all() or norm == 0.0:
            skipped += 1
            continue
        names.append(npy_path.stem.removesuffix('_encoding'))
        vectors.append(vec / norm)

    if not vectors:
        raise RuntimeError(f'No valid .npy embeddings found in {encodings_dir}')

    # Keep only embeddings matching the dominant dimensionality
    dims = [v.shape[0] for v in vectors]
    dominant_dim = max(set(dims), key=dims.count)
    filtered = [(n, v) for n, v in zip(names, vectors) if v.shape[0] == dominant_dim]
    skipped += len(vectors) - len(filtered)

    matrix = np.stack([v for _, v in filtered], axis=0)
    return [n for n, _ in filtered], matrix, skipped


def run_encodings_benchmark(encodings_dir: Path, thresholds, top_k: int = 5):
    """Measure pairwise impostor cosine similarity distribution and FAR across thresholds."""
    names, matrix, skipped = load_normalized_encodings(encodings_dir)
    count = len(names)
    print(f'Loaded {count} normalized {matrix.shape[1]}-d embeddings from {encodings_dir}')
    if skipped:
        print(f'Skipped {skipped} invalid or mismatched-dimension file(s).')
    if count < 2:
        print('Need at least 2 embeddings to compute pairwise similarities.')
        return 1

    sim_matrix = matrix @ matrix.T
    tri_i, tri_j = np.triu_indices(count, k=1)
    pair_scores = sim_matrix[tri_i, tri_j]
    total_pairs = pair_scores.size

    print(f'Total unique user pairs evaluated: {total_pairs:,}\n')
    print('Pairwise Similarity Distribution (assumed different users):')
    print(f'  min    : {pair_scores.min():.4f}')
    print(f'  p05    : {np.percentile(pair_scores, 5):.4f}')
    print(f'  median : {np.median(pair_scores):.4f}')
    print(f'  mean   : {pair_scores.mean():.4f}')
    print(f'  p95    : {np.percentile(pair_scores, 95):.4f}')
    print(f'  p99    : {np.percentile(pair_scores, 99):.4f}')
    print(f'  p99.9  : {np.percentile(pair_scores, 99.9):.4f}')
    print(f'  max    : {pair_scores.max():.4f}\n')

    print('Threshold Sweep (False Accept Rate if all users are distinct):')
    print(f'  {"Threshold":>9} | {"Pairs >= T":>10} | {"FAR (%)":>9}')
    print(f'  {"-" * 9}-+-{"-" * 10}-+-{"-" * 9}')
    for thr in thresholds:
        hits = int(np.sum(pair_scores >= thr))
        far = (hits / total_pairs) * 100.0
        print(f'  {thr:9.2f} | {hits:10,} | {far:8.4f}%')

    if top_k > 0:
        print(f'\nTop {min(top_k, total_pairs)} Highest-Similarity Pairs (check for duplicates / same person):')
        top_indices = np.argpartition(pair_scores, -min(top_k, total_pairs))[-min(top_k, total_pairs):]
        top_indices = top_indices[np.argsort(pair_scores[top_indices])[::-1]]
        for idx in top_indices:
            i, j = int(tri_i[idx]), int(tri_j[idx])
            print(f'  {pair_scores[idx]:.4f}  {names[i]}  <-->  {names[j]}')
    return 0


def run_compare_probe(encodings_dir: Path, probe_path: Path, expected_user: str | None, thresholds):
    """Compare a probe face image against all saved embeddings."""
    from services.face_detection import compare_encodings, extract_face_encoding

    if not probe_path.exists():
        print(f'Probe image not found: {probe_path}', file=sys.stderr)
        return 1

    probe_emb = extract_face_encoding(str(probe_path), require_liveness=False)
    if probe_emb is None:
        print(f'Could not extract a single clear face from: {probe_path}', file=sys.stderr)
        return 1

    names, matrix, _ = load_normalized_encodings(encodings_dir)
    probe_norm = probe_emb / np.linalg.norm(probe_emb)
    scores = matrix @ probe_norm
    order = np.argsort(scores)[::-1]

    print(f'Probe: {probe_path} (compared against {len(names)} enrolled users)\n')
    print('Top 5 Matches:')
    for rank, idx in enumerate(order[:5], start=1):
        tag = '  [EXPECTED]' if expected_user and names[idx] == expected_user else ''
        print(f'  #{rank}: {scores[idx]:.4f}  {names[idx]}{tag}')

    if expected_user:
        if expected_user in names:
            exp_idx = names.index(expected_user)
            exp_score = float(scores[exp_idx])
            print(f'\nExpected user "{expected_user}" similarity: {exp_score:.4f}')
            print(f'  {"Threshold":>9} | {"Accepted?":>9} | {"Other Users >= T":>16}')
            print(f'  {"-" * 9}-+-{"-" * 9}-+-{"-" * 16}')
            for thr in thresholds:
                matched, _ = compare_encodings(matrix[exp_idx], probe_norm, threshold=thr)
                impostors = int(np.sum((scores >= thr) & (np.arange(len(names)) != exp_idx)))
                print(f'  {thr:9.2f} | {str(matched):>9} | {impostors:16}')
        else:
            print(f'\nWarning: expected user "{expected_user}" not found in {encodings_dir}')
    return 0


def _load_active_thresholds(db_path: Path = Path('database.db')):
    """Read active threshold settings from database.db, falling back to code defaults."""
    import sqlite3
    from services.face_detection import (
        DEFAULT_AI_THRESHOLD,
        DEFAULT_LIVENESS_THRESHOLD,
        DEFAULT_MIN_HUMAN_DET_SCORE,
        DEFAULT_SAME_PERSON_ANGLE_THRESHOLD,
    )

    values = {
        'ai_threshold': DEFAULT_AI_THRESHOLD,
        'same_person_angle_threshold': DEFAULT_SAME_PERSON_ANGLE_THRESHOLD,
        'liveness_threshold': DEFAULT_LIVENESS_THRESHOLD,
        'min_human_det_score': DEFAULT_MIN_HUMAN_DET_SCORE,
    }
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path))
            for key, raw in conn.execute(
                'SELECT key, value FROM system_settings WHERE key IN (?, ?, ?, ?)',
                tuple(values.keys()),
            ):
                try:
                    parsed = float(raw)
                    if 0.0 <= parsed <= 1.0:
                        values[key] = parsed
                except (TypeError, ValueError):
                    pass
            conn.close()
        except sqlite3.Error:
            pass
    return values


def run_angles_evaluation(angles_dir: Path):
    """Evaluate all saved registration angle photos for quality, liveness, pose, and consistency."""
    import cv2
    from services.face_detection import (
        REQUIRED_REGISTRATION_ANGLES,
        FaceAnalysisError,
        FaceLivenessError,
        HumanFaceValidationError,
        analyze_human_face,
        compare_encodings,
        evaluate_registration_angle,
    )

    if not angles_dir.is_dir():
        print(f'Angles directory not found: {angles_dir}', file=sys.stderr)
        return 1

    active = _load_active_thresholds()
    angle_match_threshold = active['same_person_angle_threshold']
    liveness_threshold = active['liveness_threshold']
    min_det_score = active['min_human_det_score']

    baseline = None
    rows = []
    print(f'Evaluating angles in {angles_dir}')
    print(
        f'Active thresholds -> ai={active["ai_threshold"]:.2f}, '
        f'angle_match={angle_match_threshold:.2f}, '
        f'liveness={liveness_threshold:.2f}, '
        f'det_score={min_det_score:.2f}\n'
    )
    print(
        f'  {"Angle":<6} | {"Det":>5} | {"Live":>5} | {"Yaw":>6} | {"Pitch":>6} | '
        f'{"Sim":>6} | {"Bright":>6} | {"Sharp":>7} | Status'
    )
    print('  ' + '-' * 84)

    for angle in REQUIRED_REGISTRATION_ANGLES:
        matches = list(angles_dir.glob(f'{angle}.*'))
        if not matches:
            print(f'  {angle:<6} | MISSING')
            continue
        img_path = matches[0]
        img = cv2.imread(str(img_path))  # pylint: disable=no-member
        if img is None:
            print(f'  {angle:<6} | UNREADABLE ({img_path.name})')
            continue

        try:
            res = analyze_human_face(
                img,
                require_liveness=True,
                min_det_score=min_det_score,
                liveness_threshold=liveness_threshold,
            )
        except (HumanFaceValidationError, FaceLivenessError, FaceAnalysisError) as err:
            print(f'  {angle:<6} | FAIL: {err}')
            continue

        x1, y1, x2, y2 = res['bbox']
        gray = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)  # pylint: disable=no-member
        brightness = float(np.mean(gray))
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())  # pylint: disable=no-member
        live_str = f'{res["live_score"]:.3f}' if res['live_score'] is not None else 'n/a'
        sim_val = None

        if angle == 'front':
            baseline = res
            sim_val = 1.0
            sim_str = '1.000'
            ok_angle, msg = evaluate_registration_angle(angle, res['yaw'], res['pitch'])
        else:
            if baseline is not None:
                same, sim = compare_encodings(
                    baseline['embedding'], res['embedding'], angle_match_threshold
                )
                sim_val = float(sim)
                sim_str = f'{sim:.3f}'
                ok_angle, msg = evaluate_registration_angle(
                    angle, res['yaw'], res['pitch'], baseline=baseline
                )
                if not same:
                    msg = f'IDENTITY MISMATCH ({sim:.3f} < {angle_match_threshold:.2f})'
            else:
                sim_str = 'n/a'
                ok_angle, msg = False, 'Missing valid front baseline'

        rows.append({
            'angle': angle,
            'det': float(res['det_score']),
            'live': res['live_score'],
            'yaw': float(res['yaw']),
            'pitch': float(res['pitch']),
            'sim': sim_val,
            'bright': brightness,
            'sharp': sharpness,
        })

        status = 'OK' if ok_angle else msg
        print(
            f'  {angle:<6} | {res["det_score"]:5.3f} | {live_str:>5} | {res["yaw"]:6.3f} | '
            f'{res["pitch"]:6.3f} | {sim_str:>6} | {brightness:6.1f} | {sharpness:7.1f} | {status}'
        )

    if rows:
        det_vals = [r['det'] for r in rows]
        live_vals = [r['live'] for r in rows if r['live'] is not None]
        yaw_vals = [r['yaw'] for r in rows]
        pitch_vals = [r['pitch'] for r in rows]
        sim_vals = [r['sim'] for r in rows if r['sim'] is not None]
        non_front_sims = [r['sim'] for r in rows if r['angle'] != 'front' and r['sim'] is not None]
        bright_vals = [r['bright'] for r in rows]
        sharp_vals = [r['sharp'] for r in rows]

        def _fmt(vals, fmt):
            return f'{min(vals):{fmt}}' if vals else 'n/a', f'{max(vals):{fmt}}' if vals else 'n/a'

        det_min, det_max = _fmt(det_vals, '5.3f')
        live_min, live_max = _fmt(live_vals, '5.3f')
        yaw_min, yaw_max = _fmt(yaw_vals, '6.3f')
        pitch_min, pitch_max = _fmt(pitch_vals, '6.3f')
        sim_min, sim_max = _fmt(sim_vals, '6.3f')
        bright_min, bright_max = _fmt(bright_vals, '6.1f')
        sharp_min, sharp_max = _fmt(sharp_vals, '7.1f')

        print('  ' + '-' * 84)
        print(
            f'  {"MIN":<6} | {det_min:>5} | {live_min:>5} | {yaw_min:>6} | '
            f'{pitch_min:>6} | {sim_min:>6} | {bright_min:>6} | {sharp_min:>7}'
        )
        print(
            f'  {"MAX":<6} | {det_max:>5} | {live_max:>5} | {yaw_max:>6} | '
            f'{pitch_max:>6} | {sim_max:>6} | {bright_max:>6} | {sharp_max:>7}'
        )
        if non_front_sims:
            print(
                f'\n  Non-front angle similarity vs. front: '
                f'min={min(non_front_sims):.3f}, max={max(non_front_sims):.3f}'
            )
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description='Test and tune face recognition thresholds.')
    parser.add_argument(
        '--mode',
        choices=('encodings', 'compare', 'angles'),
        default='encodings',
        help='Benchmark mode to run (default: encodings).',
    )
    parser.add_argument(
        '--encodings-dir',
        type=Path,
        default=Path('static/uploads/encodings'),
        help='Directory containing saved .npy embeddings.',
    )
    parser.add_argument(
        '--thresholds',
        type=float,
        nargs='+',
        default=list(DEFAULT_THRESHOLDS),
        help='Cosine similarity thresholds to evaluate.',
    )
    parser.add_argument(
        '--top-k',
        type=int,
        default=5,
        help='Number of closest pairs to display in encodings mode.',
    )
    parser.add_argument('--probe', type=Path, help='Probe image path for compare mode.')
    parser.add_argument('--expected-user', type=str, help='Expected username stem for compare mode.')
    parser.add_argument('--angles-dir', type=Path, help='User angle folder for angles mode.')
    return parser


def main():
    args = build_parser().parse_args()
    if args.mode == 'encodings':
        return run_encodings_benchmark(args.encodings_dir, args.thresholds, top_k=args.top_k)
    if args.mode == 'compare':
        if not args.probe:
            print('--probe is required for --mode compare', file=sys.stderr)
            return 2
        return run_compare_probe(args.encodings_dir, args.probe, args.expected_user, args.thresholds)
    if args.mode == 'angles':
        if not args.angles_dir:
            print('--angles-dir is required for --mode angles', file=sys.stderr)
            return 2
        return run_angles_evaluation(args.angles_dir)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

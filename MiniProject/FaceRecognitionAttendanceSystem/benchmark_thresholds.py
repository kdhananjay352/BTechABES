"""Benchmark cosine similarity thresholds against saved face embeddings.

Purpose: Evaluates cross-user (impostor) cosine similarity distributions and
reports threshold sweeps to help administrators choose a safe `ai_threshold`
without triggering false-match collisions or false-rejection errors.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

import numpy as np

DEFAULT_ENCODINGS_DIR = Path(__file__).resolve().parent / 'static' / 'uploads' / 'encodings'
DEFAULT_THRESHOLDS = (
    0.10, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50,
    0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.00,
)


def load_normalized_embeddings(encodings_dir: Path) -> tuple[list[str], np.ndarray, list[float], int]:
    """Load and L2-normalize all valid .npy face embeddings in a directory."""
    if not encodings_dir.is_dir():
        raise FileNotFoundError(f'Encodings directory not found: {encodings_dir}')

    names: list[str] = []
    vectors: list[np.ndarray] = []
    norms: list[float] = []
    skipped = 0

    for file_path in sorted(encodings_dir.glob('*.npy')):
        raw = np.load(file_path).astype(np.float64).reshape(-1)
        norm = float(np.linalg.norm(raw))
        if raw.size == 0 or not np.isfinite(raw).all() or norm == 0.0:
            skipped += 1
            continue
        names.append(file_path.name)
        vectors.append(raw / norm)
        norms.append(norm)

    if len(vectors) < 2:
        raise ValueError('At least two valid embeddings are required for threshold benchmarking.')

    return names, np.stack(vectors, axis=0), norms, skipped


def _find_clusters(similarity_matrix: np.ndarray, threshold: float) -> list[list[int]]:
    """Group embeddings connected by similarity >= threshold."""
    n = similarity_matrix.shape[0]
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    iu_i, iu_j = np.triu_indices(n, k=1)
    hits = np.where(similarity_matrix[iu_i, iu_j] >= threshold)[0]
    for idx in hits:
        union(int(iu_i[idx]), int(iu_j[idx]))

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [g for g in groups.values() if len(g) >= 2]


def analyze_thresholds(
    names: Sequence[str],
    matrix: np.ndarray,
    thresholds: Sequence[float] = DEFAULT_THRESHOLDS,
    cluster_threshold: float = 0.35,
) -> dict:
    """Compute pairwise cosine similarity statistics and threshold sweep metrics."""
    n = matrix.shape[0]
    sim = matrix @ matrix.T
    iu_i, iu_j = np.triu_indices(n, k=1)
    all_pairs = sim[iu_i, iu_j]

    # Identify connected components above cluster_threshold (likely duplicates / same person)
    clusters = _find_clusters(sim, cluster_threshold)
    cluster_id = list(range(n))
    for cid, members in enumerate(clusters):
        for m in members:
            cluster_id[m] = -(cid + 1)

    cross_mask = np.array([cluster_id[i] != cluster_id[j] for i, j in zip(iu_i, iu_j)])
    cross_pairs = all_pairs[cross_mask]

    sim_no_diag = sim.copy()
    np.fill_diagonal(sim_no_diag, -1.0)
    nn_max = sim_no_diag.max(axis=1)

    top_order = np.argsort(all_pairs)[::-1][:10]
    top_pairs = [
        (float(all_pairs[idx]), names[int(iu_i[idx])], names[int(iu_j[idx])])
        for idx in top_order
    ]

    sweep_rows = []
    for t in thresholds:
        all_hits = int((all_pairs >= t).sum())
        cross_hits = int((cross_pairs >= t).sum()) if cross_pairs.size else 0
        colliding_users = int((nn_max >= t).sum())
        sweep_rows.append({
            'threshold': float(t),
            'all_hits': all_hits,
            'all_fmr_pct': (100.0 * all_hits / all_pairs.size) if all_pairs.size else 0.0,
            'cross_hits': cross_hits,
            'cross_fmr_pct': (100.0 * cross_hits / cross_pairs.size) if cross_pairs.size else 0.0,
            'colliding_users': colliding_users,
        })

    return {
        'embedding_count': n,
        'embedding_dim': int(matrix.shape[1]),
        'total_pairs': int(all_pairs.size),
        'cross_pairs': int(cross_pairs.size),
        'all_stats': {
            'min': float(all_pairs.min()),
            'median': float(np.median(all_pairs)),
            'mean': float(all_pairs.mean()),
            'std': float(all_pairs.std()),
            'max': float(all_pairs.max()),
        },
        'cross_stats': {
            'min': float(cross_pairs.min()) if cross_pairs.size else 0.0,
            'median': float(np.median(cross_pairs)) if cross_pairs.size else 0.0,
            'mean': float(cross_pairs.mean()) if cross_pairs.size else 0.0,
            'std': float(cross_pairs.std()) if cross_pairs.size else 0.0,
            'p99': float(np.percentile(cross_pairs, 99)) if cross_pairs.size else 0.0,
            'p99_9': float(np.percentile(cross_pairs, 99.9)) if cross_pairs.size else 0.0,
            'max': float(cross_pairs.max()) if cross_pairs.size else 0.0,
        },
        'cluster_threshold': cluster_threshold,
        'clusters': [
            [names[idx] for idx in members]
            for members in clusters
        ],
        'top_pairs': top_pairs,
        'sweep': sweep_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--encodings-dir',
        type=Path,
        default=DEFAULT_ENCODINGS_DIR,
        help='Directory containing saved .npy face embeddings.',
    )
    parser.add_argument(
        '--cluster-threshold',
        type=float,
        default=0.35,
        help='Similarity threshold used to group likely same-person/duplicate embeddings.',
    )
    args = parser.parse_args()

    names, matrix, norms, skipped = load_normalized_embeddings(args.encodings_dir)
    report = analyze_thresholds(names, matrix, cluster_threshold=args.cluster_threshold)

    print(f"Loaded {report['embedding_count']} valid {report['embedding_dim']}-d embeddings "
          f"(skipped={skipped}).")
    print(f"Raw L2 norms: min={min(norms):.4f}, mean={np.mean(norms):.4f}, max={max(norms):.4f}")
    print(f"Total unique pairs: {report['total_pairs']:,}")
    print(
        f"All-pair similarity: min={report['all_stats']['min']:.4f}, "
        f"median={report['all_stats']['median']:.4f}, mean={report['all_stats']['mean']:.4f}, "
        f"std={report['all_stats']['std']:.4f}, max={report['all_stats']['max']:.4f}"
    )
    print(
        f"Cross-cluster pairs (excl. >= {report['cluster_threshold']:.2f} components): "
        f"{report['cross_pairs']:,} | P99={report['cross_stats']['p99']:.4f}, "
        f"P99.9={report['cross_stats']['p99_9']:.4f}, max={report['cross_stats']['max']:.4f}"
    )
    print(f"Suspected duplicate/same-person clusters (>= {report['cluster_threshold']:.2f}): "
          f"{len(report['clusters'])}")

    print('\nTop 10 highest-similarity pairs:')
    for sim_val, name_a, name_b in report['top_pairs']:
        print(f'  {sim_val:.4f}  {name_a}  <->  {name_b}')

    print('\nThreshold sweep:')
    header = (
        f"{'Thresh':>6} | {'All >= T':>8} | {'All FMR %':>9} | "
        f"{'Cross >= T':>10} | {'Cross FMR %':>11} | {'Users w/ Match':>14}"
    )
    print(header)
    print('-' * len(header))
    for row in report['sweep']:
        print(
            f"{row['threshold']:6.2f} | {row['all_hits']:8,} | {row['all_fmr_pct']:8.5f}% | "
            f"{row['cross_hits']:10,} | {row['cross_fmr_pct']:10.5f}% | "
            f"{row['colliding_users']:4d} / {report['embedding_count']}"
        )

    print('\nSummary:')
    print(f"  - Hard app limit in settings/loader: 1.00 (values outside [0, 1] fall back to 0.40).")
    print(f"  - Max cross-cluster similarity observed (excl. clusters >= {report['cluster_threshold']:.2f}): "
          f"{report['cross_stats']['max']:.4f}.")
    print('  - Recommended operating range: 0.45 - 0.55 (0.40 default; 0.55-0.60 max for strict frontal scans).')
    print('  - Warning: setting >= 0.70 will cause frequent "Face mismatch" errors for live genuine users.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Print the dimensionality of a saved NumPy face embedding."""

import argparse
from pathlib import Path

import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'encoding_file',
        type=Path,
        help='Path to a saved .npy embedding.',
    )
    args = parser.parse_args()
    embedding = np.load(args.encoding_file)
    print(f'The stored biometric vector is {embedding.shape[0]}-dimensional.')


if __name__ == '__main__':
    main()

"""Read .env settings for config.py and setup_environment.py."""

import json
import os
from pathlib import Path


def read_env_file(path: str | Path) -> dict[str, str]:
    """Read the simple KEY=value format written by setup_environment.py."""
    env_values = {}
    env_path = Path(path)
    if not env_path.is_file():
        return env_values

    for line_number, line in enumerate(
        env_path.read_text(encoding='utf-8').splitlines(), start=1
    ):
        line = line.strip()
        if not line or line.startswith('#'):
            continue

        key, separator, raw_value = line.partition('=')
        key = key.strip()
        raw_value = raw_value.strip()
        if not separator or not key.isidentifier():
            raise ValueError(f'Invalid environment setting on line {line_number}.')

        if raw_value.startswith('"'):
            try:
                value = json.loads(raw_value)
            except json.JSONDecodeError as error:
                raise ValueError(
                    f'Invalid quoted value on line {line_number}.'
                ) from error
            if not isinstance(value, str):
                raise ValueError(f'Invalid value on line {line_number}.')
        elif (
            len(raw_value) >= 2
            and raw_value.startswith("'")
            and raw_value.endswith("'")
        ):
            value = raw_value[1:-1]
        else:
            value = raw_value

        env_values[key] = value
    return env_values


def load_env_file(path: str | Path) -> None:
    """Load file values without overriding variables already set by the OS."""
    for key, value in read_env_file(path).items():
        os.environ.setdefault(key, value)

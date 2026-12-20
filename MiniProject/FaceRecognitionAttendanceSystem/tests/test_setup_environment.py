# Purpose: Tests setup_environment.py and .env parsing/writing in env_loader.py.

import base64
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from env_loader import load_env_file, read_env_file
from setup_environment import (
    build_argument_parser,
    collect_settings,
    get_missing_requirements,
    setup_virtual_environment,
    virtualenv_python,
    write_env_file,
)


class EnvironmentSetupTests(unittest.TestCase):
    def test_environment_file_round_trips_special_values(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / '.env'
            values = {
                'APP_ENV': 'development',
                'SMTP_PASSWORD': 'secret with # and = characters',
            }

            write_env_file(env_path, values)

            self.assertEqual(read_env_file(env_path), values)
            if os.name == 'posix':
                self.assertEqual(
                    stat.S_IMODE(env_path.stat().st_mode),
                    0o600,
                )

    def test_environment_file_does_not_override_process_environment(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / '.env'
            env_path.write_text(
                'SETUP_TEST_EXISTING="file-value"\n'
                'SETUP_TEST_NEW="loaded-value"\n',
                encoding='utf-8',
            )
            test_environment = {
                'SETUP_TEST_EXISTING': 'process-value',
            }

            with patch.dict(os.environ, test_environment, clear=False):
                load_env_file(env_path)

                self.assertEqual(
                    os.environ['SETUP_TEST_EXISTING'],
                    'process-value',
                )
                self.assertEqual(
                    os.environ['SETUP_TEST_NEW'],
                    'loaded-value',
                )

    def test_virtualenv_python_path_matches_operating_system(self):
        venv_dir = Path('/project/.venv')

        self.assertEqual(
            virtualenv_python(venv_dir, system='Windows'),
            venv_dir / 'Scripts' / 'python.exe',
        )
        self.assertEqual(
            virtualenv_python(venv_dir, system='Darwin'),
            venv_dir / 'bin' / 'python',
        )

    @patch('setup_environment.subprocess.run')
    def test_setup_skips_pip_install_when_all_pinned_packages_are_present(
        self,
        run,
    ):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            requirements_file = root / 'requirement.txt'
            requirements_file.write_text(
                'Example_Package==1.2.3\n',
                encoding='utf-8',
            )
            python_executable = root / 'venv-python'
            python_executable.touch()
            run.return_value = SimpleNamespace(
                stdout='[{"name":"example-package","version":"1.2.3"}]'
            )

            with (
                patch('setup_environment.VENV_DIR', root / '.venv'),
                patch(
                    'setup_environment.REQUIREMENTS_FILE',
                    requirements_file,
                ),
                patch(
                    'setup_environment.virtualenv_python',
                    return_value=python_executable,
                ),
            ):
                setup_virtual_environment(skip_install=False)

        self.assertEqual(run.call_count, 1)
        self.assertIn('list', run.call_args.args[0])

    @patch('setup_environment.subprocess.run')
    def test_setup_installs_requirements_when_package_is_missing(self, run):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            requirements_file = root / 'requirement.txt'
            requirements_file.write_text(
                'Example_Package==1.2.3\n',
                encoding='utf-8',
            )
            python_executable = root / 'venv-python'
            python_executable.touch()
            run.side_effect = [
                SimpleNamespace(stdout='[]'),
                SimpleNamespace(stdout='', stderr=''),
            ]

            with (
                patch('setup_environment.VENV_DIR', root / '.venv'),
                patch(
                    'setup_environment.REQUIREMENTS_FILE',
                    requirements_file,
                ),
                patch(
                    'setup_environment.virtualenv_python',
                    return_value=python_executable,
                ),
            ):
                setup_virtual_environment(skip_install=False)

        self.assertEqual(run.call_count, 2)
        install_command = run.call_args.args[0]
        self.assertIn('install', install_command)
        self.assertIn(str(requirements_file), install_command)

    @patch('setup_environment.subprocess.run')
    def test_missing_requirement_parser_reports_unpinned_entries(self, run):
        run.return_value = SimpleNamespace(stdout='[]')
        with tempfile.TemporaryDirectory() as temp_dir:
            requirements_file = Path(temp_dir) / 'requirement.txt'
            requirements_file.write_text('Example_Package\n', encoding='utf-8')

            with self.assertRaisesRegex(ValueError, 'name==version'):
                get_missing_requirements('/venv/python', requirements_file)

    def test_setup_generates_keys_and_removes_legacy_plaintext_smtp_settings(self):
        args = build_argument_parser().parse_args(['--non-interactive'])

        with patch.dict(os.environ, {}, clear=True):
            settings = collect_settings(
                args,
                {
                    'CUSTOM_SETTING': 'keep-me',
                    'PASSWORD_RESET_EMAIL_MODE': 'smtp',
                    'SMTP_PASSWORD': 'old-plaintext-secret',
                },
                interactive=False,
            )

        self.assertEqual(settings['APP_ENV'], 'development')
        self.assertEqual(len(settings['SECRET_KEY']), 64)
        self.assertEqual(
            len(base64.urlsafe_b64decode(settings['SMTP_ENCRYPTION_KEY'])),
            32,
        )
        self.assertEqual(settings['CUSTOM_SETTING'], 'keep-me')
        self.assertNotIn('SMTP_PASSWORD', settings)
        self.assertNotIn('PASSWORD_RESET_EMAIL_MODE', settings)
        self.assertNotIn('SMTP_HOST', settings)


if __name__ == '__main__':
    unittest.main()

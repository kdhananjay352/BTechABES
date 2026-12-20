"""Settings consumed by app.py; reads local .env values through env_loader.py."""

import os
from pathlib import Path

from env_loader import load_env_file

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_env_file(Path(BASE_DIR) / '.env')


class Config:
    """Configuration class for Face Attendance System."""

    APP_ENV = os.environ.get('APP_ENV', 'development').strip().lower()
    SMTP_ENCRYPTION_KEY = os.environ.get('SMTP_ENCRYPTION_KEY', '')

    SECRET_KEY = os.environ.get('SECRET_KEY')
    if not SECRET_KEY:
        raise RuntimeError('SECRET_KEY environment variable must be configured.')
    SQLALCHEMY_DATABASE_URI = 'sqlite:///' + \
        os.path.join(BASE_DIR, 'database.db')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024

    SMTP_TIMEOUT = int(os.environ.get('SMTP_TIMEOUT', '10'))
    EMAIL_AUDIT_LOG = os.environ.get(
        'EMAIL_AUDIT_LOG',
        os.path.join(BASE_DIR, 'logs', 'email_delivery.log'),
    )
    PUBLIC_BASE_URL = os.environ.get(
        'PUBLIC_BASE_URL', 'http://127.0.0.1:8080'
    ).rstrip('/')

    # Upload directories
    UPLOAD_FOLDER_FACES = os.path.join(BASE_DIR, 'static', 'uploads', 'faces')
    UPLOAD_FOLDER_ENCODINGS = os.path.join(
        BASE_DIR, 'static', 'uploads', 'encodings')
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg'}

#!/usr/bin/env python3
"""Provision an administrator account through a local interactive prompt."""

# Purpose: Standalone admin-provisioning CLI; tests/test_create_admin.py tests its provision helper.

import sys
from getpass import getpass

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError


def provision_admin_user(username, email, password):
    """Create an admin user after checking input and existing accounts."""
    from extensions import db
    from models import User

    username = username.strip().lower()
    email = email.strip().lower()
    if not username or len(username) > 50 or any(char.isspace() for char in username):
        raise ValueError('Username must be 1-50 characters with no spaces.')
    if (
        not email
        or len(email) > 120
        or email.count('@') != 1
        or any(char.isspace() for char in email)
    ):
        raise ValueError('Enter a valid email address (maximum 120 characters).')
    if len(password) < 12:
        raise ValueError('Administrator passwords must be at least 12 characters.')

    existing_user = User.query.filter(
        (func.lower(User.username) == username)
        | (func.lower(User.email) == email)
    ).first()
    if existing_user:
        raise ValueError('A user with that username or email already exists.')

    admin = User(
        username=username,
        email=email,
        role='admin',
        is_active=True,
    )
    admin.set_password(password)
    db.session.add(admin)
    try:
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        raise ValueError(
            'A user with that username or email already exists.'
        ) from error
    return admin


def main():
    try:
        from app import app

        username = input('Admin username: ')
        email = input('Admin email: ')
        password = getpass('Admin password (minimum 12 characters): ')
        confirmation = getpass('Confirm admin password: ')
        if password != confirmation:
            raise ValueError('Passwords do not match.')

        with app.app_context():
            admin = provision_admin_user(username, email, password)
            admin_username = admin.username
        print(f'Administrator account {admin_username!r} created.')
        return 0
    except (RuntimeError, ValueError) as error:
        print(f'Unable to create administrator: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

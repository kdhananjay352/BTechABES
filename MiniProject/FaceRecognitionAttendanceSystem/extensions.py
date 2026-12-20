"""Shared Flask extension instances initialized by app.py and used by routes/services."""

from typing import Any

from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect

db = SQLAlchemy()


class Model(db.Model):
    __abstract__ = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


login_manager = LoginManager()
csrf = CSRFProtect()

login_manager.login_view = 'auth.login'  # pyright: ignore[reportAttributeAccessIssue]
login_manager.login_message_category = 'info'


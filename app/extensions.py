"""
Flask extension singletons.

Kept in a separate module so both the app factory (app/__init__.py) and the
models/blueprints can import them without creating circular imports.
"""
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_migrate import Migrate

db = SQLAlchemy()
migrate = Migrate()  # Alembic-ready: `flask db init/migrate/upgrade`
login_manager = LoginManager()

# Where to redirect anonymous users who hit an @login_required view.
login_manager.login_view = "auth.login"
login_manager.login_message = "Please sign in to continue."
login_manager.login_message_category = "warning"

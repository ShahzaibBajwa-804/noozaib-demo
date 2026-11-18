"""
Shared Flask extension instances.

Kept in their own module (rather than inside __init__.py) so that models,
routes, and the app factory can all import them without circular-import
issues.
"""

from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect

db = SQLAlchemy()
csrf = CSRFProtect()
login_manager = LoginManager()
# render_as_batch lets Alembic ALTER SQLite tables too; harmless on PostgreSQL.
migrate = Migrate(compare_type=True, render_as_batch=True)

# Default limits are intentionally generous (they apply site-wide as a
# backstop); the security-sensitive endpoints (login, register,
# forgot-password) set their own tighter per-route limits via the
# @limiter.limit(...) decorator where they're defined. In-memory storage
# is fine for a single-process deployment of this size — see
# .env.example / README for switching to a shared Redis backend if the
# app is ever run with multiple worker processes.
limiter = Limiter(key_func=get_remote_address, default_limits=["200 per minute"])

login_manager.login_view = "admin.login"
login_manager.login_message = "Please log in to access the admin panel."
login_manager.login_message_category = "warning"

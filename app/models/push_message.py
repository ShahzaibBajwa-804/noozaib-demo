from datetime import datetime

from app.extensions import db


class PushMessage(db.Model):
    """Log of announcements an admin sent to subscribers."""

    __tablename__ = "push_messages"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), nullable=False)
    body = db.Column(db.String(300), nullable=False)
    url = db.Column(db.String(300), nullable=True)
    sent_count = db.Column(db.Integer, default=0, nullable=False)
    failed_count = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

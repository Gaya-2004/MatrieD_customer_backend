from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, inspect
from sqlalchemy.sql import func
from sqlalchemy.orm import Session
from ..db import Base


class KDSTerminalSession(Base):
    """
    Server-side revocable session store for KDS terminal tokens (Phase 0.5).
    Bound to jti + restaurant_id + device_id so terminals can be revoked centrally.
    """
    __tablename__ = "kds_terminal_sessions"

    id = Column(Integer, primary_key=True, index=True)
    jti = Column(String(64), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=False, index=True)
    device_id = Column(String(128), nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


def ensure_kds_session_table(db: Session) -> None:
    """Create kds_terminal_sessions if missing (keeps Phase 0.5 deployable before Phase 1)."""
    bind = db.get_bind()
    if bind is not None and not inspect(bind).has_table(KDSTerminalSession.__tablename__):
        KDSTerminalSession.__table__.create(bind=bind, checkfirst=True)

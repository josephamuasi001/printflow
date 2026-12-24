"""employee_photos: an employee's profile picture (I2), set by the Owner/Admin.

One row per employee who has a picture; removing the picture deletes the
row (the employee themselves is never deleted). The picture is always a
256 × 256 PNG that PrintFlow drew itself from what was uploaded (see
services/employee_photos.py): the uploaded file is never stored, so hidden
data such as a photo's location never reaches the database. Kept in the
database so it travels with every backup.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.types import UTCDateTime

# A 256 × 256 PNG is far smaller; the database refuses anything bigger.
PHOTO_MAX_BYTES = 300_000


class EmployeePhoto(Base):
    __tablename__ = "employee_photos"
    __table_args__ = (
        CheckConstraint(f"length(png) BETWEEN 1 AND {PHOTO_MAX_BYTES}", name="png_size"),
        CheckConstraint("length(sha256) = 64", name="sha256_length"),
    )

    employee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("employees.id", ondelete="RESTRICT"), primary_key=True
    )
    png: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    updated_by_employee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )

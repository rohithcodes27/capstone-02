from datetime import datetime

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.db.database import Base


class SQLiteDateTime(TypeDecorator[datetime]):
	impl = String
	cache_ok = True

	def process_bind_param(self, value: datetime | None, dialect) -> str | None:
		return value.isoformat() if value is not None else None

	def process_result_value(self, value: str | None, dialect) -> datetime | None:
		return datetime.fromisoformat(value) if value is not None else None


class DeviceRow(Base):
	__tablename__ = "devices"

	device_id: Mapped[str] = mapped_column(String, primary_key=True)
	name: Mapped[str] = mapped_column(String)
	device_type: Mapped[str] = mapped_column(String)
	ip_address: Mapped[str] = mapped_column(String)
	status: Mapped[str] = mapped_column(String)


class AlertRow(Base):
	__tablename__ = "alerts"

	id: Mapped[int] = mapped_column(primary_key=True)
	device_id: Mapped[str] = mapped_column(String)
	message: Mapped[str] = mapped_column(String)
	timestamp: Mapped[datetime] = mapped_column(SQLiteDateTime())
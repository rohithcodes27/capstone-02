from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models import AlertResponse, DeviceCreate, DeviceResponse, StatusUpdate
from app.repositories.sqlalchemy_device_repository import SQLAlchemyDeviceRepository
from app.services.device_service import DeviceService


@pytest.fixture
def engine(tmp_path):
	engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
	Base.metadata.create_all(bind=engine)
	yield engine
	engine.dispose()


def test_repository_devices_and_service_alert_survive_commit(engine) -> None:
	with Session(engine) as session:
		repository = SQLAlchemyDeviceRepository(session)
		service = DeviceService(repository)
		device = DeviceCreate(
			device_id="router-01", name="Main router", device_type="router",
			ip_address="192.168.1.10", status="online",
		)
		assert repository.get_device("missing") is None
		assert repository.update_status("missing", "offline") is None
		assert isinstance(service.register(device), DeviceResponse)
		assert service.list()[0].ip_address == device.ip_address
		assert repository.update_status("router-01", StatusUpdate(status="online")).status == "online"
		assert service.update_status("router-01", "offline").status == "offline"
		assert len(repository.list_alerts()) == 1
		session.commit()

	with Session(engine) as session:
		repository = SQLAlchemyDeviceRepository(session)
		assert repository.get_device("router-01").status == "offline"
		assert repository.list_devices()[0].ip_address == device.ip_address
		alert = repository.list_alerts()[0]
		assert alert.device_id == "router-01"
		assert alert.message == "Device router-01 went offline."
		assert alert.timestamp.utcoffset() == timedelta(0)


@pytest.mark.parametrize("tz", [None, timezone.utc, timezone(timedelta(hours=5, minutes=30))])
def test_alert_timestamps_round_trip(engine, tz) -> None:
	alert = AlertResponse(device_id="router-01", message="Test", timestamp=datetime(2026, 12, 1, 10, 30, tzinfo=tz))
	with Session(engine) as session:
		repository = SQLAlchemyDeviceRepository(session)
		assert repository.save_alert(alert) == alert
		session.commit()
	with Session(engine) as session:
		stored = SQLAlchemyDeviceRepository(session).list_alerts()[0]
		assert stored.timestamp == alert.timestamp
		assert stored.timestamp.utcoffset() == alert.timestamp.utcoffset()


def test_repository_does_not_commit(engine) -> None:
	with Session(engine) as session:
		repository = SQLAlchemyDeviceRepository(session)
		repository.add_device(DeviceResponse(
			device_id="router-01", name="Main router", device_type="router",
			ip_address="192.168.1.10", status="online",
		))
		repository.save_alert(AlertResponse(device_id="router-01", message="Test", timestamp=datetime.now(timezone.utc)))
		session.flush()
		session.rollback()
	with Session(engine) as session:
		repository = SQLAlchemyDeviceRepository(session)
		assert repository.list_devices() == []
		assert repository.list_alerts() == []
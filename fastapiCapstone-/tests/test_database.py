import asyncio
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import database
from app.db.models import AlertRow, DeviceRow
from app import main
from app.main import app
from app.models import DeviceCreate
from app.repositories.sqlalchemy_device_repository import SQLAlchemyDeviceRepository
from app.services.device_service import DeviceService


def test_tables_match_response_fields() -> None:
	engine = create_engine("sqlite://")
	try:
		database.Base.metadata.create_all(bind=engine)
		inspector = inspect(engine)
		assert set(inspector.get_table_names()) == {"devices", "alerts"}
		assert set(DeviceRow.__table__.columns.keys()) == {
			"device_id", "name", "device_type", "ip_address", "status"
		}
		assert set(AlertRow.__table__.columns.keys()) == {
			"id", "device_id", "message", "timestamp"
		}
	finally:
		engine.dispose()


def test_session_commits_and_closes(monkeypatch) -> None:
	session = Mock()
	monkeypatch.setattr(database, "SessionLocal", lambda: session)
	dependency = database.get_session()
	assert next(dependency) is session
	with pytest.raises(StopIteration):
		next(dependency)
	session.commit.assert_called_once()
	session.rollback.assert_not_called()
	session.close.assert_called_once()


@pytest.mark.parametrize("commit_fails", [False, True])
def test_session_rolls_back_and_closes_on_exception(monkeypatch, commit_fails) -> None:
	session = Mock()
	monkeypatch.setattr(database, "SessionLocal", lambda: session)
	dependency = database.get_session()
	next(dependency)
	with pytest.raises(ValueError):
		if commit_fails:
			session.commit.side_effect = ValueError("commit failed")
			next(dependency)
		else:
			dependency.throw(ValueError("request failed"))
	session.rollback.assert_called_once()
	session.close.assert_called_once()


def test_offline_transition_rolls_back_status_and_alert_together(monkeypatch, tmp_path) -> None:
	engine = create_engine(
		f"sqlite:///{tmp_path / 'rollback.db'}",
		connect_args={"check_same_thread": False},
	)
	database.Base.metadata.create_all(bind=engine)
	monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))

	try:
		setup_dependency = database.get_session()
		setup_session = next(setup_dependency)
		DeviceService(SQLAlchemyDeviceRepository(setup_session)).register(
			DeviceCreate(
				device_id="router-01",
				name="Main router",
				device_type="router",
				ip_address="192.168.1.10",
				status="online",
			)
		)
		with pytest.raises(StopIteration):
			next(setup_dependency)

		request_dependency = database.get_session()
		request_session = next(request_dependency)
		service = DeviceService(SQLAlchemyDeviceRepository(request_session))
		service.update_status("router-01", "offline")
		request_session.flush()

		with pytest.raises(RuntimeError, match="injected after flush"):
			request_dependency.throw(RuntimeError("injected after flush"))

		with Session(engine) as verification_session:
			device = verification_session.get(DeviceRow, "router-01")
			alerts = verification_session.scalars(select(AlertRow)).all()
			assert device is not None
			assert device.status == "online"
			assert alerts == []
	finally:
		engine.dispose()


def test_request_session_is_function_scoped() -> None:
	assert any(
		dependency.dependency is database.get_session and dependency.scope == "function"
		for dependency in app.router.dependencies
	)


def test_startup_creates_tables_and_commits_before_response(monkeypatch, tmp_path) -> None:
	engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
	session = Mock()
	monkeypatch.setattr(main, "engine", engine)
	monkeypatch.setattr(database, "SessionLocal", lambda: session)
	response_statuses = []

	async def receive():
		return {"type": "http.request", "body": b"", "more_body": False}

	async def send(message):
		if message["type"] == "http.response.start":
			session.commit.assert_called_once()
			session.close.assert_called_once()
			response_statuses.append(message["status"])

	async def run_request():
		async with app.router.lifespan_context(app):
			assert set(inspect(engine).get_table_names()) == {"devices", "alerts"}
			await app(
				{
					"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
					"method": "GET", "scheme": "http", "path": "/health",
					"raw_path": b"/health", "query_string": b"", "headers": [],
					"client": ("testclient", 1234), "server": ("testserver", 80),
				},
				receive,
				send,
			)

	try:
		asyncio.run(run_request())
		assert response_statuses == [200]
	finally:
		engine.dispose()
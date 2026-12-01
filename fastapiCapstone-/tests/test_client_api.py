import json
import logging
import re
import sys
from collections.abc import Iterator
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app import dependencies
from app.db.database import Base, get_session
from app.db.models import AlertRow, DeviceRow
from app.main import app
from app import main


@pytest.fixture
def client_and_session_factory(tmp_path, monkeypatch):
	engine = create_engine(
		f"sqlite:///{tmp_path / 'testclient.db'}",
		connect_args={"check_same_thread": False},
	)
	Base.metadata.create_all(bind=engine)
	test_session_factory = sessionmaker(bind=engine, expire_on_commit=False)
	original_overrides = app.dependency_overrides.copy()
	monkeypatch.setattr(main, "engine", engine)

	def override_get_session() -> Iterator[Session]:
		session = test_session_factory()
		try:
			yield session
			session.commit()
		except BaseException:
			session.rollback()
			raise
		finally:
			session.close()

	assert dependencies.get_session is get_session
	app.dependency_overrides[get_session] = override_get_session
	try:
		with TestClient(app) as client:
			yield client, test_session_factory
	finally:
		app.dependency_overrides.clear()
		app.dependency_overrides.update(original_overrides)
		engine.dispose()


def test_testclient_request_ids_and_completion_json(client_and_session_factory, capfd) -> None:
	client, _ = client_and_session_factory
	app_logger = logging.getLogger("app")
	handler = next(
		handler
		for handler in app_logger.handlers
		if getattr(handler, "_netpulse_structlog_handler", False)
	)
	original_stream = handler.stream
	handler.setStream(sys.stderr)
	try:
		responses = [
			client.get("/health"),
			client.get("/health", headers={"X-Request-ID": "lab-client-301"}),
			client.get("/health", headers={"X-Request-ID": "invalid trace"}),
		]
	finally:
		handler.setStream(original_stream)

	assert all(response.status_code == 200 for response in responses)
	generated_id = responses[0].headers["X-Request-ID"]
	assert re.fullmatch(r"[0-9a-f]{32}", generated_id)
	assert responses[1].headers["X-Request-ID"] == "lab-client-301"
	invalid_id_replacement = responses[2].headers["X-Request-ID"]
	assert re.fullmatch(r"[0-9a-f]{32}", invalid_id_replacement)
	assert invalid_id_replacement != "invalid trace"

	captured = capfd.readouterr()
	json_events = [
		json.loads(line)
		for line in captured.err.splitlines()
		if line.startswith("{")
	]
	completion_events = [
		event for event in json_events if event.get("event") == "request_completed"
	]
	assert len(completion_events) == 3
	for event, response in zip(completion_events, responses):
		assert event["level"] == "info"
		assert event["timestamp"]
		datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
		assert event["request_id"] == response.headers["X-Request-ID"]
		assert event["method"] == "GET"
		assert event["path"] == "/health"
		assert event["status_code"] == 200


def test_testclient_domain_errors_and_offline_alert_persist_once(client_and_session_factory) -> None:
	client, test_session_factory = client_and_session_factory
	device = {
		"device_id": "TC-301",
		"name": "TestClient router",
		"device_type": "router",
		"ip_address": "192.168.30.1",
		"status": "online",
	}
	created = client.post("/devices", json=device)
	assert created.status_code == 201
	assert created.json() == device
	assert client.post("/devices", json=device).status_code == 409
	assert client.get("/devices/missing-tc-301").status_code == 404
	assert client.post("/devices", json={**device, "ip_address": "invalid"}).status_code == 422

	first_update = client.patch("/devices/TC-301/status", json={"status": "offline"})
	repeated_update = client.patch("/devices/TC-301/status", json={"status": "offline"})
	assert first_update.status_code == repeated_update.status_code == 200
	assert first_update.json()["status"] == "offline"
	alerts = client.get("/alerts").json()
	assert len(alerts) == 1
	assert alerts[0]["device_id"] == "TC-301"
	assert alerts[0]["message"] == "Device TC-301 went offline."

	with test_session_factory() as session:
		stored_device = session.get(DeviceRow, "TC-301")
		stored_alerts = session.scalars(
			select(AlertRow).where(AlertRow.device_id == "TC-301")
		).all()
		assert stored_device is not None
		assert stored_device.status == "offline"
		assert len(stored_alerts) == 1
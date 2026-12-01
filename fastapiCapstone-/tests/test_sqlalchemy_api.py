import asyncio
import json
import re
from urllib.parse import urlsplit

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import structlog
from structlog.testing import capture_logs
from starlette.requests import Request
from starlette.responses import Response

from app.db import database
from app.dependencies import get_device_repository, get_device_service
from app.main import app, echo_request_id
from app.repositories.contracts import DeviceRepository
from app.services.device_service import DeviceService


@pytest.fixture
def database_engine(monkeypatch, tmp_path):
	engine = create_engine(
		f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False}
	)
	database.Base.metadata.create_all(bind=engine)
	monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))
	yield engine
	engine.dispose()


def request(application, method, path, body=None, request_id=None, include_response_headers=False):
	async def run():
		messages = []
		payload = json.dumps(body).encode() if body is not None else b""
		parsed_path = urlsplit(path)
		headers = [(b"content-type", b"application/json")]
		if request_id is not None:
			headers.append((b"x-request-id", request_id.encode()))

		async def receive():
			return {"type": "http.request", "body": payload, "more_body": False}

		async def send(message):
			messages.append(message)

		await application(
			{
				"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
				"method": method, "scheme": "http", "path": parsed_path.path,
				"raw_path": parsed_path.path.encode(),
				"query_string": parsed_path.query.encode(),
				"headers": headers,
				"client": ("testclient", 1234), "server": ("testserver", 80),
			},
			receive,
			send,
		)
		response_start = next(
			message for message in messages if message["type"] == "http.response.start"
		)
		status = response_start["status"]
		content = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
		result = (status, json.loads(content))
		if include_response_headers:
			response_headers = {
				key.decode().lower(): value.decode()
				for key, value in response_start["headers"]
			}
			return (*result, response_headers)
		return result

	return asyncio.run(run())


def test_http_device_workflow_persists_and_preserves_contract(database_engine) -> None:
	device = {
		"device_id": "router-01", "name": "Main router", "device_type": "router",
		"ip_address": "192.168.1.10", "status": "online",
	}
	status, created = request(app, "POST", "/devices", device)
	assert status == 201
	assert created == device
	assert request(app, "GET", "/devices/router-01") == (200, device)
	assert request(app, "POST", "/devices", device)[0] == 409
	assert request(app, "GET", "/devices/missing")[0] == 404
	assert request(app, "PATCH", "/devices/missing/status", {"status": "offline"})[0] == 404
	assert request(app, "POST", "/devices", {**device, "ip_address": "invalid"})[0] == 422
	assert request(app, "PATCH", "/devices/router-01/status", {"status": "invalid"})[0] == 422
	assert request(app, "GET", "/devices/summary") == (200, {
		"total_devices": 1, "online_count": 1, "offline_count": 0, "device_types": ["router"],
	})
	assert request(app, "GET", "/devices/router-01/probe") == (200, {
		"device_id": "router-01", "reachable": True, "simulated": True,
	})
	assert request(app, "GET", "/devices/missing/probe")[0] == 404
	assert request(app, "PATCH", "/devices/router-01/status", {"status": "offline"})[0] == 200
	assert request(app, "PATCH", "/devices/router-01/status", {"status": "offline"})[0] == 200
	status, alerts = request(app, "GET", "/alerts")
	assert status == 200
	assert len(alerts) == 1
	assert alerts[0]["device_id"] == "router-01"
	assert alerts[0]["message"] == "Device router-01 went offline."
	assert alerts[0]["timestamp"].endswith("Z")
	assert request(app, "GET", "/devices")[1][0]["status"] == "offline"
	assert request(app, "GET", "/health") == (200, {"status": "ok"})


def test_registration_logs_request_and_success_once(database_engine) -> None:
	device = {
		"device_id": "router-logs-01", "name": "Logging router", "device_type": "router",
		"ip_address": "192.168.1.20", "status": "online",
	}
	with capture_logs() as log_events:
		status, response = request(app, "POST", "/devices", device)

	assert status == 201
	assert response["device_id"] == device["device_id"]
	assert [entry["event"] for entry in log_events] == [
		"device_registration_requested",
		"device_registered",
		"request_completed",
	]
	assert all(
		entry["device_id"] == device["device_id"]
		for entry in log_events
		if entry["event"] in {"device_registration_requested", "device_registered"}
	)
	assert log_events[-1]["status_code"] == 201


def test_domain_error_handlers_log_exactly_one_safe_warning(database_engine) -> None:
	device = {
		"device_id": "duplicate-01", "name": "Duplicate router", "device_type": "router",
		"ip_address": "192.168.1.21", "status": "online",
	}
	assert request(app, "POST", "/devices", device)[0] == 201

	with capture_logs() as log_events:
		duplicate_status, duplicate_body = request(app, "POST", "/devices", device)
		missing_status, missing_body = request(app, "GET", "/devices/missing-01")

	warnings = [entry for entry in log_events if entry.get("log_level") == "warning"]
	assert duplicate_status == 409
	assert duplicate_body == {"detail": "Device 'duplicate-01' already exists"}
	assert missing_status == 404
	assert missing_body == {"detail": "Device 'missing-01' was not found"}
	assert len(warnings) == 2
	assert {(entry["error_type"], entry["device_id"]) for entry in warnings} == {
		("DeviceAlreadyExistsError", "duplicate-01"),
		("DeviceNotFoundError", "missing-01"),
	}
	assert all(entry["event"] == "domain_error" for entry in warnings)


def test_request_completed_logs_template_status_duration_and_request_id(database_engine) -> None:
	with capture_logs() as log_events:
		status, _ = request(
			app,
			"GET",
			"/devices/missing-completion?token=must-not-be-logged",
			request_id="completion-trace-01",
		)

	completed_events = [
		entry for entry in log_events if entry.get("event") == "request_completed"
	]
	assert status == 404
	assert len(completed_events) == 1
	completed = completed_events[0]
	assert completed["method"] == "GET"
	assert completed["path"] == "/devices/{device_id}"
	assert completed["status_code"] == 404
	assert completed["duration_ms"] >= 0
	assert "must-not-be-logged" not in repr(completed)


def test_unexpected_error_response_keeps_request_id(database_engine) -> None:
	def fail_service():
		raise RuntimeError("test-only failure")

	previous_override = app.dependency_overrides.get(get_device_service)
	app.dependency_overrides[get_device_service] = fail_service
	try:
		client = TestClient(app, raise_server_exceptions=False)
		response = client.get(
			"/devices", headers={"X-Request-ID": "unexpected-trace-01"}
		)
	finally:
		if previous_override is None:
			app.dependency_overrides.pop(get_device_service, None)
		else:
			app.dependency_overrides[get_device_service] = previous_override

	assert response.status_code == 500
	assert response.text == "Internal Server Error"
	assert response.headers["X-Request-ID"] == "unexpected-trace-01"


def test_initial_offline_device_does_not_create_alert(database_engine) -> None:
	device = {
		"device_id": "switch-01", "name": "Switch", "device_type": "switch",
		"ip_address": "192.168.1.11", "status": "offline",
	}
	assert request(app, "POST", "/devices", device)[0] == 201
	assert request(app, "GET", "/alerts") == (200, [])


def test_request_shares_session_and_repository(database_engine) -> None:
	test_app = FastAPI(dependencies=[Depends(database.get_session, scope="function")])

	@test_app.get("/")
	def check(
		repository: DeviceRepository = Depends(get_device_repository),
		service: DeviceService = Depends(get_device_service),
		session=Depends(database.get_session, scope="function"),
	):
		return {"same_repository": service._repository is repository, "same_session": repository._session is session}

	assert request(test_app, "GET", "/") == (200, {"same_repository": True, "same_session": True})


@pytest.mark.parametrize(
	("method", "path", "body", "expected_status"),
	[
		("GET", "/health", None, 200),
		("GET", "/devices/missing", None, 404),
		(
			"POST",
			"/devices",
			{
				"device_id": "invalid-ip",
				"name": "Invalid device",
				"device_type": "router",
				"ip_address": "not-an-ip",
				"status": "online",
			},
			422,
		),
	],
)
def test_request_id_is_echoed_for_success_and_handled_errors(
	database_engine, method, path, body, expected_status
) -> None:
	status, _, response_headers = request(
		app,
		method,
		path,
		body,
		request_id="lab-trace-201",
		include_response_headers=True,
	)

	assert status == expected_status
	assert response_headers["x-request-id"] == "lab-trace-201"


@pytest.mark.parametrize(
	("request_id", "expected_request_id"),
	[
		("lab-trace-201", "lab-trace-201"),
		("contains spaces", None),
		("x" * 65, None),
		("", None),
		(None, None),
	],
)
def test_request_id_is_validated_or_generated(
	database_engine, request_id, expected_request_id
) -> None:
	status, _, response_headers = request(
		app,
		"GET",
		"/health",
		request_id=request_id,
		include_response_headers=True,
	)

	assert status == 200
	actual_request_id = response_headers["x-request-id"]
	if expected_request_id is None:
		assert re.fullmatch(r"[0-9a-f]{32}", actual_request_id)
	else:
		assert actual_request_id == expected_request_id


def test_request_context_is_cleared_on_success_and_exception() -> None:
	async def exercise_middleware():
		structlog.contextvars.bind_contextvars(stale="previous-request")
		request = Request(
			{
				"type": "http",
				"asgi": {"version": "3.0"},
				"http_version": "1.1",
				"method": "GET",
				"scheme": "http",
				"path": "/",
				"raw_path": b"/",
				"query_string": b"",
				"headers": [(b"x-request-id", b"request-ctx-1")],
				"client": ("testclient", 1234),
				"server": ("testserver", 80),
			}
		)

		async def call_next(request: Request) -> Response:
			assert structlog.contextvars.get_contextvars() == {
				"request_id": "request-ctx-1"
			}
			return Response(status_code=200)

		response = await echo_request_id(request, call_next)
		context_after_success = structlog.contextvars.get_contextvars()

		async def fail_next(request: Request) -> Response:
			assert structlog.contextvars.get_contextvars() == {
				"request_id": "request-ctx-1"
			}
			raise RuntimeError("request failed")

		with pytest.raises(RuntimeError, match="request failed"):
			await echo_request_id(request, fail_next)
		context_after_exception = structlog.contextvars.get_contextvars()
		return response, context_after_success, context_after_exception

	response, context_after_success, context_after_exception = asyncio.run(
		exercise_middleware()
	)
	assert response.headers["X-Request-ID"] == "request-ctx-1"
	assert context_after_success == {}
	assert context_after_exception == {}
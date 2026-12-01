import asyncio
import io
import json
import logging
from datetime import datetime

import structlog
import pytest
from starlette.requests import Request
from starlette.responses import Response

from app.logging_config import configure_logging
from app.main import echo_request_id


def test_logging_configuration_emits_one_json_event_without_duplicate_handlers() -> None:
	configure_logging()
	app_logger = logging.getLogger("app")
	json_handlers = [
		handler
		for handler in app_logger.handlers
		if getattr(handler, "_netpulse_structlog_handler", False)
	]
	assert len(json_handlers) == 1

	handler = json_handlers[0]
	original_stream = handler.stream
	output = io.StringIO()
	handler.setStream(output)
	try:
		configure_logging()
		assert sum(
			getattr(existing, "_netpulse_structlog_handler", False)
			for existing in app_logger.handlers
		) == 1
		structlog.get_logger("app.test").info(
			"device_registered", device_id="RTR-203"
		)
		handler.flush()
		lines = output.getvalue().splitlines()
	finally:
		handler.setStream(original_stream)

	assert len(lines) == 1
	event = json.loads(lines[0])
	assert {"event", "level", "timestamp", "device_id"} <= event.keys()
	assert event["event"] == "device_registered"
	assert event["level"] == "info"
	assert event["device_id"] == "RTR-203"
	datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))


def test_json_logging_redacts_exact_sensitive_fields_case_insensitively() -> None:
	configure_logging()
	app_logger = logging.getLogger("app")
	handler = next(
		handler
		for handler in app_logger.handlers
		if getattr(handler, "_netpulse_structlog_handler", False)
	)
	original_stream = handler.stream
	output = io.StringIO()
	handler.setStream(output)
	try:
		structlog.get_logger("app.redaction_test").info(
			"redaction_demo",
			token="DEMO-DO-NOT-USE",
			device_id="RTRTEST",
			Password="FAKE-PASSWORD",
			API_Key="FAKE-API-KEY",
			AUTHORIZATION="FAKE-AUTHORIZATION",
			Secret="FAKE-SECRET",
			safe_field="preserved",
			api_key_suffix="not-an-exact-sensitive-field-name",
		)
		handler.flush()
	finally:
		handler.setStream(original_stream)

	serialized_event = output.getvalue()
	event = json.loads(serialized_event)
	assert event["event"] == "redaction_demo"
	assert event["token"] == "***"
	assert event["Password"] == "***"
	assert event["API_Key"] == "***"
	assert event["AUTHORIZATION"] == "***"
	assert event["Secret"] == "***"
	assert event["device_id"] == "RTRTEST"
	assert event["safe_field"] == "preserved"
	assert event["api_key_suffix"] == "not-an-exact-sensitive-field-name"
	assert "DEMO-DO-NOT-USE" not in serialized_event


def test_unexpected_error_is_reraised_with_safe_stack_and_one_completion_log() -> None:
	configure_logging()
	app_logger = logging.getLogger("app")
	handler = next(
		handler
		for handler in app_logger.handlers
		if getattr(handler, "_netpulse_structlog_handler", False)
	)
	original_stream = handler.stream
	output = io.StringIO()
	handler.setStream(output)

	async def run_request():
		request = Request(
			{
				"type": "http",
				"asgi": {"version": "3.0"},
				"http_version": "1.1",
				"method": "GET",
				"scheme": "http",
				"path": "/unexpected",
				"raw_path": b"/unexpected",
				"query_string": b"token=query-secret",
				"headers": [(b"x-request-id", b"error-trace-01")],
				"client": ("testclient", 1234),
				"server": ("testserver", 80),
			}
		)

		async def fail_request(request):
			raise RuntimeError("DATABASE_URL=connection-secret")

		with pytest.raises(RuntimeError):
			await echo_request_id(request, fail_request)
		assert structlog.contextvars.get_contextvars() == {}

	try:
		asyncio.run(run_request())
	finally:
		handler.setStream(original_stream)

	entries = [json.loads(line) for line in output.getvalue().splitlines()]
	assert [entry["event"] for entry in entries] == [
		"unexpected_request_error",
		"request_completed",
	]
	error_event, completion_event = entries
	assert error_event["level"] == "error"
	assert error_event["exception_type"] == "RuntimeError"
	assert error_event["stack_trace"]
	assert completion_event["status_code"] == 500
	assert completion_event["request_id"] == "error-trace-01"
	assert "/unexpected" in completion_event["path"]
	assert "connection-secret" not in output.getvalue()
	assert "query-secret" not in output.getvalue()


def test_request_completed_json_includes_context_and_excludes_query() -> None:
	configure_logging()
	app_logger = logging.getLogger("app")
	handler = next(
		handler
		for handler in app_logger.handlers
		if getattr(handler, "_netpulse_structlog_handler", False)
	)
	original_stream = handler.stream
	output = io.StringIO()
	handler.setStream(output)

	async def run_request():
		request = Request(
			{
				"type": "http",
				"asgi": {"version": "3.0"},
				"http_version": "1.1",
				"method": "GET",
				"scheme": "http",
				"path": "/devices/RTR-201",
				"raw_path": b"/devices/RTR-201",
				"query_string": b"token=query-secret",
				"headers": [(b"x-request-id", b"completion-trace-01")],
				"client": ("testclient", 1234),
				"server": ("testserver", 80),
			}
		)

		async def call_next(request: Request) -> Response:
			assert structlog.contextvars.get_contextvars() == {
				"request_id": "completion-trace-01"
			}
			return Response(status_code=404)

		response = await echo_request_id(request, call_next)
		return response, structlog.contextvars.get_contextvars()

	try:
		response, remaining_context = asyncio.run(run_request())
	finally:
		handler.setStream(original_stream)

	assert response.headers["X-Request-ID"] == "completion-trace-01"
	assert remaining_context == {}
	entries = [json.loads(line) for line in output.getvalue().splitlines()]
	assert len(entries) == 1
	completed = entries[0]
	assert completed["event"] == "request_completed"
	assert completed["request_id"] == "completion-trace-01"
	assert completed["method"] == "GET"
	assert completed["path"] == "/devices/RTR-201"
	assert completed["status_code"] == 404
	assert completed["duration_ms"] >= 0
	assert "query-secret" not in output.getvalue()

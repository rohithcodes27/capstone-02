from contextlib import asynccontextmanager
import re
from time import perf_counter
from uuid import uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
import structlog

from app.db.database import Base, engine, get_session
from app.db import models as db_models
from app.logging_config import configure_logging
from app.routes.alerts import router as alerts_router
from app.routes.devices import router as devices_router
from app.routes.health import router as health_router
from app.services.device_service import DeviceAlreadyExistsError, DeviceNotFoundError


logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
	configure_logging()
	Base.metadata.create_all(bind=engine)
	yield


app = FastAPI(
	title="Device API",
	lifespan=lifespan,
	dependencies=[Depends(get_session, scope="function")],
)


def _request_path(request: Request) -> str:
	route_path = getattr(request.scope.get("route"), "path", None)
	return route_path if isinstance(route_path, str) else request.url.path


def _safe_device_id(device_id: str) -> str:
	if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device_id):
		return device_id
	return "[redacted]"


@app.middleware("http")
async def echo_request_id(request: Request, call_next):
	structlog.contextvars.clear_contextvars()
	request_id = request.headers.get("X-Request-ID")
	if request_id is None or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id) is None:
		request_id = uuid4().hex
	structlog.contextvars.bind_contextvars(request_id=request_id)
	request.state.request_id = request_id
	started_at = perf_counter()
	status_code = 500
	path = request.url.path
	try:
		response = await call_next(request)
		status_code = response.status_code
		path = _request_path(request)
		response.headers["X-Request-ID"] = request_id
		return response
	except Exception as error:
		path = _request_path(request)
		logger.exception(
			"unexpected_request_error",
			exception_type=type(error).__name__,
			method=request.method,
			path=path,
		)
		raise
	finally:
		logger.info(
			"request_completed",
			method=request.method,
			path=path,
			status_code=status_code,
			duration_ms=round((perf_counter() - started_at) * 1000, 3),
		)
		structlog.contextvars.clear_contextvars()


@app.exception_handler(DeviceAlreadyExistsError)
async def device_already_exists_handler(
	request: Request, error: DeviceAlreadyExistsError
) -> JSONResponse:
	logger.warning(
		"domain_error",
		error_type=type(error).__name__,
		device_id=_safe_device_id(error.device_id),
	)
	return JSONResponse(status_code=409, content={"detail": str(error)})


@app.exception_handler(DeviceNotFoundError)
async def device_not_found_handler(
	request: Request, error: DeviceNotFoundError
) -> JSONResponse:
	logger.warning(
		"domain_error",
		error_type=type(error).__name__,
		device_id=_safe_device_id(error.device_id),
	)
	return JSONResponse(status_code=404, content={"detail": str(error)})


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, error: Exception) -> PlainTextResponse:
	return PlainTextResponse(
		"Internal Server Error",
		status_code=500,
		headers={"X-Request-ID": request.state.request_id},
	)


app.include_router(devices_router)
app.include_router(alerts_router)
app.include_router(health_router)

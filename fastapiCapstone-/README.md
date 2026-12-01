# Device API

A small modular FastAPI service for registering and managing network devices. Routes handle HTTP requests, the service layer applies device rules, the repository stores data in SQLite, and the events module creates alerts when a device goes offline.

Device and alert data persists in `netpulse.db` in the working directory. The application creates the SQLite tables at startup. Each request uses a session that commits on success and rolls back on failure.

## Setup

From the project root, create and activate a virtual environment, then install the dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Run

Start the development server from the project root:

```bash
python -m uvicorn app.main:app --reload
```

Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) for the interactive Swagger UI. The generated OpenAPI document is at [http://127.0.0.1:8000/openapi.json](http://127.0.0.1:8000/openapi.json).

Uvicorn is the ASGI server, and FastAPI is the ASGI application. ASGI supports asynchronous endpoints such as the simulated probe. The device CRUD handlers use synchronous `def` routes, so FastAPI runs their SQLAlchemy lookups outside the event loop. The async probe currently performs a synchronous SQLAlchemy existence lookup before its simulated await; this is a small-lab trade-off and should be offloaded to a thread pool in production. Unlike ASGI, the older WSGI interface handles requests synchronously.

## Structured Logs

Run NetPulse from the project root with `python -m uvicorn app.main:app --reload`; open [Swagger UI](http://127.0.0.1:8000/docs) to exercise the API. Each request accepts a safe 1-64 character `X-Request-ID` containing letters, numbers, `_` or `-`, or generates a UUID when the header is missing or invalid. The response returns the effective ID.

`request_id` correlates events from one HTTP request. `device_id` identifies a persisted NetPulse device and can appear across many different requests. For example, an online-to-offline transition emits JSON similar to:

```json
{"event":"device_status_changed","level":"info","timestamp":"2026-12-01T08:46:33.516154Z","request_id":"lab-trace-401","device_id":"RTR-402","old_status":"online","new_status":"offline","logger":"app.services.device_service"}
```

To trace a transition, supply the same safe ID on the request:

```bash
curl -i -X PATCH "http://127.0.0.1:8000/devices/RTR-402/status" \
	-H "Content-Type: application/json" \
	-H "X-Request-ID: lab-trace-401" \
	-d '{"status":"offline"}'
```

The response echoes `X-Request-ID`. The `offline_alert_created`, `device_status_changed`, and `request_completed` events share that `request_id`; a repeated offline-to-offline PATCH does not create another alert or repeat the status-change events.

`INFO` records successful workflow events and `request_completed`; `WARNING` records handled domain errors mapped to 404 or 409; `ERROR` records unexpected exceptions with their type and stack frames before the exception is re-raised to FastAPI. Uvicorn startup and access messages remain plain text.

The JSON logger redacts top-level fields whose exact names are `password`, `token`, `api_key`, `authorization`, or `secret`, regardless of case. This is a last-resort safety net, not permission to log sensitive data. Developers must still avoid logging whole request bodies, personal data, and nested sensitive structures, which the processor does not inspect.

Run the standalone asynchronous probe timing demo from the project root (no database or API server required):

```bash
python -m examples.async_probe_demo
```

## Endpoints

- `POST /devices` registers a device and returns `201`.
- `GET /devices` lists registered devices.
- `GET /devices/summary` returns device totals, status counts, and sorted unique device types.
- `GET /devices/{device_id}` retrieves a device.
- `PATCH /devices/{device_id}/status` updates a device to `online` or `offline`.
- `GET /alerts` lists offline alerts. An alert is created when an existing device changes from `online` to `offline`.
- `GET /health` returns `{"status":"ok"}`.

Device types are `router`, `switch`, or `server`; IP addresses must be IPv4. Status defaults to `online` when omitted during registration.

## Tests

Run the service tests from the project root:

```bash
python -m pytest -q
```

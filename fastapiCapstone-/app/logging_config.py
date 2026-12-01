import logging
import sys
import traceback

import structlog


_configured = False
_SENSITIVE_FIELDS = {"password", "token", "api_key", "authorization", "secret"}


def redact_sensitive_fields(logger, method_name, event_dict):
	for field_name in tuple(event_dict):
		if isinstance(field_name, str) and field_name.casefold() in _SENSITIVE_FIELDS:
			event_dict[field_name] = "***"
	return event_dict


def _add_safe_stack_trace(logger, method_name, event_dict):
	exc_info = event_dict.pop("exc_info", None)
	if exc_info is True:
		exc_info = sys.exc_info()
	if exc_info and exc_info[2] is not None:
		event_dict["stack_trace"] = [
			{
				"file": frame.filename,
				"line": frame.lineno,
				"function": frame.name,
			}
			for frame in traceback.extract_tb(exc_info[2])
		]
	return event_dict


def configure_logging() -> None:
	global _configured
	if _configured:
		return

	shared_processors = [
		structlog.contextvars.merge_contextvars,
		structlog.processors.add_log_level,
		structlog.processors.TimeStamper(fmt="iso", key="timestamp", utc=True),
		structlog.stdlib.add_logger_name,
		_add_safe_stack_trace,
	]
	formatter = structlog.stdlib.ProcessorFormatter(
		foreign_pre_chain=shared_processors,
		processors=[
			structlog.stdlib.ProcessorFormatter.remove_processors_meta,
			redact_sensitive_fields,
			structlog.processors.JSONRenderer(),
		],
	)
	app_logger = logging.getLogger("app")
	app_logger.setLevel(logging.INFO)
	app_logger.propagate = False

	handler = next(
		(
			existing_handler
			for existing_handler in app_logger.handlers
			if getattr(existing_handler, "_netpulse_structlog_handler", False)
		),
		None,
	)
	if handler is None:
		handler = logging.StreamHandler()
		setattr(handler, "_netpulse_structlog_handler", True)
		app_logger.addHandler(handler)
	handler.setFormatter(formatter)

	structlog.configure(
		processors=[
			*shared_processors,
			structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
		],
		logger_factory=structlog.stdlib.LoggerFactory(),
		wrapper_class=structlog.stdlib.BoundLogger,
		cache_logger_on_first_use=True,
	)
	_configured = True
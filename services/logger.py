"""Base logger and centralized logging utilities for the election system services."""

import logging
import os
import sys
import traceback
from typing import Any

LOG_FORMAT = os.getenv(
    "LOG_FORMAT",
    "%(asctime)s [%(levelname)s] [%(name)s] %(pathname)s:%(lineno)d %(funcName)s %(message)s",
)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
_configured = False
_STACK_LEVEL = 2


def setup_logging(level: str | int = LOG_LEVEL) -> None:
    global _configured
    if not _configured:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root = logging.getLogger()
        root.setLevel(level)
        if not root.handlers:
            root.addHandler(handler)
        _configured = True


class Logger:
    """Wrap standard logging methods so services share one logging pipeline."""

    def __init__(self, name: str = "services") -> None:
        setup_logging()
        self.logger = logging.getLogger(name)

    def debug(self, msg: object, *args: object, **kwargs: Any) -> None:
        kwargs.setdefault("stacklevel", _STACK_LEVEL)
        self.logger.debug(msg, *args, **kwargs)

    def info(self, msg: object, *args: object, **kwargs: Any) -> None:
        kwargs.setdefault("stacklevel", _STACK_LEVEL)
        self.logger.info(msg, *args, **kwargs)

    def warning(self, msg: object, *args: object, **kwargs: Any) -> None:
        kwargs.setdefault("stacklevel", _STACK_LEVEL)
        self.logger.warning(msg, *args, **kwargs)

    def error(self, msg: object, *args: object, **kwargs: Any) -> None:
        """Capture the current failure; private=True keeps only its stack locations."""
        error = sys.exception()
        private = kwargs.pop("private", False)
        if error is not None and private:
            setattr(error, "_private_diagnostics", True)

        # A delivery exception may be caught and logged again by a controller.
        # Keep its privacy setting when inspecting the original exception chain.
        exceptions: list[BaseException] = []
        current_error = error
        visited: set[int] = set()
        while current_error is not None and id(current_error) not in visited:
            visited.add(id(current_error))
            exceptions.append(current_error)
            private = private or getattr(current_error, "_private_diagnostics", False)
            current_error = current_error.__cause__ or current_error.__context__

        if private and exceptions:
            lines = ["Traceback (most recent call last):"]
            for failure in reversed(exceptions):
                for frame in traceback.extract_tb(failure.__traceback__):
                    lines.append(
                        f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}'
                    )
                lines.append(
                    f"{type(failure).__name__}: [private exception message omitted]"
                )
            message = str(msg) % args if args else str(msg)
            msg, args = "%s\n%s", (message, "\n".join(lines))
            kwargs["exc_info"] = False
        else:
            kwargs.setdefault("exc_info", error is not None)
        kwargs.setdefault("stacklevel", _STACK_LEVEL)
        self.logger.error(msg, *args, **kwargs)

    def critical(self, msg: object, *args: object, **kwargs: Any) -> None:
        kwargs.setdefault("stacklevel", _STACK_LEVEL)
        self.logger.critical(msg, *args, **kwargs)

    def exception(self, msg: object, *args: object, **kwargs: Any) -> None:
        kwargs.setdefault("exc_info", True)
        kwargs.setdefault("stacklevel", _STACK_LEVEL + 1)
        self.error(msg, *args, **kwargs)

    def log(self, level: int, msg: object, *args: object, **kwargs: Any) -> None:
        kwargs.setdefault("stacklevel", _STACK_LEVEL)
        self.logger.log(level, msg, *args, **kwargs)

    def log_security_event(
        self,
        action: str,
        identifier: str = "",
        outcome: str = "SUCCESS",
        details: str = "",
    ) -> None:

        self.logger.info(
            "[SECURITY EVENT] action='%s'%s outcome='%s'%s",
            action,
            f" identifier='{identifier}'" if identifier else "",
            outcome,
            f" details='{details}'" if details else "",
            stacklevel=_STACK_LEVEL,
        )

    def log_delivery_event(
        self, service: str, recipient: str, status: str, details: str = ""
    ) -> None:
        self.logger.log(
            logging.INFO if status.upper() in ("SENT", "SUCCESS") else logging.ERROR,
            "[DELIVERY] service='%s' to='%s' status='%s'%s",
            service,
            recipient,
            status,
            f" details='{details}'" if details else "",
            stacklevel=_STACK_LEVEL,
        )


def get_logger(name: str = "services") -> Logger:
    return Logger(name)

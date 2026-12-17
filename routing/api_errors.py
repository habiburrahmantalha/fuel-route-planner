"""One error envelope for every API failure: {"error": {"code", "message", "details"?}}.

Covers the planner's own errors, DRF's (bad JSON, wrong method, validation, throttling)
and anything unexpected, so clients only ever parse one shape.
"""

import logging

from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from .services.exceptions import PlannerError

logger = logging.getLogger("routing")

# DRF exception -> stable machine code (DRF's own default_code where it is already clear).
CODES = {
    exceptions.ValidationError: "invalid_request",
    exceptions.ParseError: "malformed_request",
    exceptions.MethodNotAllowed: "method_not_allowed",
    exceptions.UnsupportedMediaType: "unsupported_media_type",
    exceptions.NotAcceptable: "not_acceptable",
    exceptions.NotFound: "not_found",
    exceptions.Throttled: "rate_limited",
}


def api_exception_handler(exc, context):
    if isinstance(exc, PlannerError):
        return Response({"error": exc.as_dict()}, status=exc.status_code)

    response = drf_exception_handler(exc, context)
    if response is None:  # not an API exception: a bug. Log it, don't leak internals.
        logger.exception("Unhandled error in %s", context.get("view").__class__.__name__)
        return Response(
            {"error": {"code": "internal_error", "message": "Something went wrong on our side."}}, status=500
        )

    code = next((c for cls, c in CODES.items() if isinstance(exc, cls)), getattr(exc, "default_code", "error"))
    error = {"code": code}
    if isinstance(exc, exceptions.ValidationError):
        error |= {"message": "Invalid parameters.", "details": response.data}
    else:
        error["message"] = str(exc.detail)
        if isinstance(exc, exceptions.Throttled) and exc.wait is not None:
            error["details"] = {"retry_after_seconds": round(exc.wait)}
    response.data = {"error": error}
    return response

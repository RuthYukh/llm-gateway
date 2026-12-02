from fastapi import Request
from fastapi.responses import JSONResponse


class GatewayError(Exception):
    """An error raised by the gateway itself, returned in Anthropic's error shape
    so that existing SDK clients parse it like any other API error."""

    def __init__(self, status_code: int, error_type: str, message: str):
        self.status_code = status_code
        self.error_type = error_type
        self.message = message


def error_body(error_type: str, message: str) -> dict:
    return {"type": "error", "error": {"type": error_type, "message": message}}


async def gateway_error_handler(_: Request, exc: GatewayError) -> JSONResponse:
    return JSONResponse(error_body(exc.error_type, exc.message), status_code=exc.status_code)

"""Service-layer errors. Services raise these; one handler turns them into JSON.

Keeping HTTP out of services means the same logic is callable from routers,
background tasks and tests, while clients still get a stable `code` to branch on.
"""


class ServiceError(Exception):
    status_code = 400

    def __init__(self, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.headers = headers


class BadRequest(ServiceError):
    status_code = 422


class Unauthorized(ServiceError):
    status_code = 401


class Forbidden(ServiceError):
    status_code = 403


class NotFound(ServiceError):
    status_code = 404


class Conflict(ServiceError):
    status_code = 409


class Gone(ServiceError):
    status_code = 410


class TooManyRequests(ServiceError):
    status_code = 429


class ServiceUnavailable(ServiceError):
    status_code = 503

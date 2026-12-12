class AppError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message


def missing() -> AppError:
    return AppError(404, "not_found", "Record not found")

"""Custom exceptions for the project.

This module defines AlembicError, intended for raising/propagating
errors that occur while interacting with Alembic or migrations.
"""


class AlembicError(RuntimeError):
    """Raised for Alembic/migration related failures.

    Parameters
    - message: Human-friendly error message
    """

    def __init__(self, message: str):
        super().__init__(message)

    def __str__(self) -> str:
        return super().__str__()


__all__ = ["AlembicError"]

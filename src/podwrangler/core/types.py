"""Core annotated scalar type aliases.

These are the only type aliases permitted at the foundation layer —
they carry no runtime dependencies beyond ``typing`` and ``pydantic``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

__all__ = ["NonEmptyStr", "Port", "PositiveInt", "Timeout"]

type NonEmptyStr = Annotated[str, Field(min_length=1)]
type PositiveInt = Annotated[int, Field(gt=0)]
type Port = Annotated[int, Field(ge=1, le=65535)]
type Timeout = Annotated[float, Field(gt=0.0)]

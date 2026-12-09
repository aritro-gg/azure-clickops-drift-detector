from typing import Any, Literal

from pydantic import BaseModel, Field


class BaselineResource(BaseModel):
    resource_id: str = Field(min_length=10)
    resource_type: str
    source_address: str
    expected: dict[str, Any]


class BaselineImport(BaseModel):
    resources: list[BaselineResource] = Field(min_length=1, max_length=10000)


class EventStatusUpdate(BaseModel):
    status: Literal["open", "resolved"]

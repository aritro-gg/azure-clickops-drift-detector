from typing import Any, Literal

from pydantic import BaseModel, Field


class BaselineResource(BaseModel):
    resource_id: str = Field(min_length=10)
    resource_type: str
    source_address: str
    expected: dict[str, Any]


class BaselineImport(BaseModel):
    resources: list[BaselineResource] = Field(min_length=1, max_length=10000)
    source_revision: str | None = Field(default=None, max_length=200)
    pipeline_run_id: str | None = Field(default=None, max_length=200)


class EventStatusUpdate(BaseModel):
    status: Literal["open", "resolved"]


class IacPrincipalCreate(BaseModel):
    principal_id: str = Field(min_length=3, max_length=128)
    display_name: str = Field(min_length=1, max_length=120)


class WebhookCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=10, max_length=500)
    channel_type: Literal["generic", "slack", "teams"] = "generic"
    min_severity: Literal["informational", "moderate", "high"] = "moderate"

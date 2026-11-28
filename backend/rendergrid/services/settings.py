"""Admin-editable settings. One validated schema per key; unknown keys are refused.

Only the cost model lives here today. Its prices are *the user's* inputs — RenderGrid ships with
none, because prices change and differ by region and plan. Until prices are entered, the cost
estimator shows measured usage and no money figures."""

import uuid

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from rendergrid.models import AppSetting


class CostModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: str = Field("USD", pattern=r"^[A-Z]{3}$")
    # Cloud prices, as the user reads them from their provider's pricing page.
    s3_per_gb_month: float | None = Field(None, ge=0, le=100, description="Object storage, per GB-month")
    sqs_per_million: float | None = Field(None, ge=0, le=100, description="Queue requests, per million")
    sqs_free_per_month: int | None = Field(None, ge=0, le=100_000_000, description="Free requests per month, if any")
    cloud_vcpu_hour: float | None = Field(None, ge=0, le=100,
                                          description="Hypothetical cloud compute, per vCPU-hour (comparison only)")
    # Local running cost.
    electricity_per_kwh: float | None = Field(None, ge=0, le=10)
    watts_per_busy_worker: float | None = Field(None, ge=0, le=500,
                                                description="Your estimate of extra power draw per busy worker")
    source_note: str = Field("", max_length=300, description="Where the prices came from, and when")


SCHEMAS: dict[str, type[BaseModel]] = {"cost_model": CostModel}


def get(db: Session, key: str) -> BaseModel:
    schema = SCHEMAS[key]
    row = db.get(AppSetting, key)
    return schema.model_validate(row.value) if row else schema()


def put(db: Session, key: str, value: dict, user_id: uuid.UUID | None) -> tuple[BaseModel, dict]:
    """Validate and store; returns the new value and the fields that changed (for the audit trail)."""
    schema = SCHEMAS[key]
    new = schema.model_validate(value)
    old = get(db, key).model_dump()
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value, row.updated_by = new.model_dump(), user_id
    db.commit()
    changed = {k: [old.get(k), v] for k, v in new.model_dump().items() if old.get(k) != v}
    return new, changed

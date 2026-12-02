"""User-confirmed quantity facts; product capacities belong to one stock item."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class PackageCapacity(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    amount: float = Field(gt=0, le=1000000)
    unit: Literal['g','kg','ml','mL','L']
    per_unit: Literal['팩','봉','통','병','개','모','장','알']
    source: Literal['package_label','user_measured']
    confirmed: Literal[True]

    @field_validator('confirmed',mode='before')
    @classmethod
    def explicit_confirmation(cls,value):
        if value is not True:raise ValueError('제품 용량 확인이 필요합니다.')
        return value


class QuantityInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    quantity: float = Field(ge=0, le=1000000)
    unit: str = Field(min_length=1, max_length=20)
    input_status: Literal['EXACT','USER_ESTIMATED'] = 'EXACT'
    package_capacity: PackageCapacity | None = None
    preparation_state: Literal['raw','cooked','unknown'] = 'raw'


class UsagePreviewRequest(QuantityInput):
    inventory_item_id: int = Field(gt=0)


class CapacityConfirmation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    package_capacity: PackageCapacity

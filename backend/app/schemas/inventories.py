from pydantic import BaseModel, ConfigDict, Field


class InventoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(None, max_length=500)
    project_id: int | None = None


class InventoryUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = Field(None, max_length=500)


class InventorySummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    project_id: int
    # How runs treat SSH host keys: off, accept_new, strict (app.host_keys).
    host_key_checking: str
    # Runs refresh the dynamic sources first unless whoever starts one unticks it.
    refresh_before_run: bool = False
    # Runs may reach only its hosts, DNS and its extra entries (app.egress_allowlist).
    egress_restricted: bool = False


class GroupCreate(BaseModel):
    name: str


class GroupUpdate(BaseModel):
    name: str


class GroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class HostCreate(BaseModel):
    hostname: str
    vars: dict = {}
    group_ids: list[int] = []


class HostUpdate(BaseModel):
    hostname: str | None = None
    vars: dict | None = None
    group_ids: list[int] | None = None


class HostOut(BaseModel):
    id: int
    hostname: str
    vars: dict
    group_ids: list[int]


class InventoryDetail(InventorySummary):
    groups: list[GroupOut]
    hosts: list[HostOut]

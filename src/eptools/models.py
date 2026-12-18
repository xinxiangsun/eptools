"""Validated public request models."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Sequence


_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}$")
_OBSID = re.compile(r"^\d{11}$")
_WXT_ROLE_ALIASES = {
    "pre_slew": "pre_pointed",
    "post_slew": "post_pointed",
}


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _validate_name(value: str, field_name: str = "name") -> str:
    if _is_blank(value):
        raise ValueError(f"{field_name} is required")
    value = str(value).strip()
    if not _SAFE_NAME.fullmatch(value):
        raise ValueError(
            f"{field_name} must start with an alphanumeric character and only "
            "contain letters, digits, '.', '_', '+' or '-'."
        )
    return value


def _validate_coordinates(ra: float, dec: float) -> None:
    if _is_blank(ra):
        raise ValueError("ra is required")
    if _is_blank(dec):
        raise ValueError("dec is required")
    ra = float(ra)
    dec = float(dec)
    if not math.isfinite(ra) or not 0.0 <= ra < 360.0:
        raise ValueError("ra must be finite and in [0, 360) degrees")
    if not math.isfinite(dec) or not -90.0 <= dec <= 90.0:
        raise ValueError("dec must be finite and in [-90, 90] degrees")


@dataclass(frozen=True)
class HostProfile:
    """SSH endpoint. Missing connection fields are loaded from ~/.ssh/config."""

    alias: str
    hostname: Optional[str] = None
    port: Optional[int] = None
    username: Optional[str] = None
    key_filename: Optional[str] = None
    password: Optional[str] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        _validate_name(self.alias, "host alias")
        if self.port is not None and not 1 <= self.port <= 65535:
            raise ValueError("SSH port must be in [1, 65535]")


@dataclass(frozen=True)
class WXTObservation:
    obs_id: str
    cmos_id: str
    role: str = "pointed"

    def __post_init__(self) -> None:
        obs_id = str(self.obs_id).strip()
        cmos_id = str(self.cmos_id).strip()
        if not _OBSID.fullmatch(obs_id):
            raise ValueError("WXT obs_id must contain exactly 11 digits")
        if not cmos_id.isdigit() or not 1 <= int(cmos_id) <= 48:
            raise ValueError("WXT cmos_id must be an integer from 1 to 48")
        role = "pointed" if _is_blank(self.role) else _WXT_ROLE_ALIASES.get(self.role, self.role)
        if role not in {"pointed", "pre_pointed", "post_pointed"}:
            raise ValueError("Unsupported WXT observation role")
        object.__setattr__(self, "obs_id", obs_id)
        object.__setattr__(self, "cmos_id", cmos_id)
        object.__setattr__(self, "role", role)


@dataclass(frozen=True)
class WXTSource:
    name: str
    observations: Sequence[WXTObservation]
    ra: float
    dec: float
    t0: str
    auto_obs: bool = False
    position_error: Optional[float] = None
    nh_galactic: Optional[float] = None
    redshift: Optional[float] = None
    is_grb: Optional[bool] = False
    gbm_cover: Optional[bool] = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _validate_name(self.name))
        _validate_coordinates(self.ra, self.dec)
        if not self.observations:
            raise ValueError("At least one WXT observation is required")
        roles = [item.role for item in self.observations]
        if self.auto_obs:
            pre = [item for item in self.observations if item.role == "pre_pointed"]
            post = [item for item in self.observations if item.role == "post_pointed"]
            if not pre or not post or len(pre) + len(post) != len(self.observations):
                raise ValueError(
                    "auto_obs requires one or more pre_pointed and post_pointed entries"
                )
            if len({item.obs_id for item in pre}) != 1:
                raise ValueError("All pre_pointed entries must use the same obs_id")
            if len({item.obs_id for item in post}) != 1:
                raise ValueError("All post_pointed entries must use the same obs_id")
            if pre[0].obs_id == post[0].obs_id:
                raise ValueError("pre_pointed and post_pointed obs_id must differ")
            if len({(item.obs_id, int(item.cmos_id)) for item in self.observations}) != len(self.observations):
                raise ValueError("WXT obs_id and cmos_id pairs must be unique")
        elif any(role != "pointed" for role in roles):
            raise ValueError("Non-pointed roles require auto_obs=True")
        elif len(self.observations) != 1:
            raise ValueError(
                "A normal pointed WXT job requires exactly one observation. "
                "For a slew, set auto_obs=True and supply the pre- and post-slew observation groups."
            )
        if _is_blank(self.t0):
            raise ValueError("WXT t0 (T0_GCN) is required")

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["observations"] = [asdict(item) for item in self.observations]
        return data


@dataclass(frozen=True)
class FXTSource:
    name: str
    ra: float
    dec: float
    t0: str
    nh_galactic: Optional[float] = None
    redshift: Optional[float] = None
    auto_obs: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _validate_name(self.name))
        _validate_coordinates(self.ra, self.dec)
        if _is_blank(self.t0):
            raise ValueError("FXT t0 (T0) is required for the archive query")
        for field in ("nh_galactic", "redshift"):
            value = getattr(self, field)
            if _is_blank(value):
                object.__setattr__(self, field, None)
            else:
                number = float(value)
                if not math.isfinite(number) or number < 0:
                    raise ValueError(f"{field} must be finite and non-negative")
                object.__setattr__(self, field, number)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_local_root(path: str) -> Path:
    return Path(path).expanduser().resolve()

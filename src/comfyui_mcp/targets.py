"""Named ComfyUI targets and the validated registry that maps names to them.

This module is configuration plus validation only — it never opens a network
connection. Credentials live on :class:`TargetAuth` and are excluded from the
model ``repr``; :meth:`TargetRegistry.public_view` is the only shape tools and
resources may expose.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable, Mapping
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AuthType = Literal["none", "bearer", "basic"]

_LOCAL_DEFAULT_URL = "http://127.0.0.1:8188"


class TargetAuth(BaseModel):
    """Authentication for one target.

    Secrets are marked ``repr=False`` so they never appear in logs or error
    messages that render the model.
    """

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    type: AuthType = "none"
    token: str | None = Field(default=None, repr=False)
    username: str | None = Field(default=None, repr=False)
    password: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def validate_credentials(self) -> TargetAuth:
        if self.type == "basic" and not self.username:
            raise ValueError("basic auth requires a username")
        return self

    @property
    def has_credentials(self) -> bool:
        """Whether this auth carries usable credential material."""
        if self.type == "basic":
            return bool(self.username)
        if self.type == "bearer":
            return bool(self.token)
        return False


class TargetConfig(BaseModel):
    """A single ComfyUI instance and how to reach it."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    name: str = ""
    url: str = _LOCAL_DEFAULT_URL
    auth: TargetAuth = Field(default_factory=TargetAuth)
    tls_verify: bool = True
    timeout_connect: int = Field(default=30, ge=1)
    timeout_read: int = Field(default=300, ge=1)
    policy_profile: str = "default"

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        parsed = urlparse(v)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("target URL must use http or https")
        if not parsed.netloc:
            raise ValueError("target URL must have a valid host")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError(
                "target URL must not contain credentials; configure them in auth instead"
            )
        return v


def _strip_userinfo(url: str) -> str:
    """Remove any ``user:password@`` component from a URL's authority."""
    parsed = urlparse(url)
    if parsed.username is None and parsed.password is None:
        return url
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return parsed._replace(netloc=netloc).geturl()


class TargetRegistry:
    """Ordered, validated mapping of target name to :class:`TargetConfig`."""

    def __init__(
        self,
        targets: Mapping[str, TargetConfig] | Iterable[TargetConfig] = (),
        default_name: str = "default",
    ) -> None:
        items: Iterable[tuple[str, TargetConfig]]
        if isinstance(targets, Mapping):
            items = targets.items()
        else:
            items = ((target.name, target) for target in targets)

        ordered: OrderedDict[str, TargetConfig] = OrderedDict()
        for key, target in items:
            name = target.name or key
            if not name:
                raise ValueError("target name must not be empty")
            if target.name and target.name != key:
                raise ValueError(
                    f"target {key!r} declares name {target.name!r}; the map key and name must match"
                )
            if name in ordered:
                raise ValueError(f"duplicate target name {name!r}; target names must be unique")
            ordered[name] = target.model_copy(update={"name": name})

        if not ordered:
            raise ValueError("target registry must contain at least one target")
        if default_name not in ordered:
            raise ValueError(
                f"default target {default_name!r} is not configured; "
                f"available targets: {sorted(ordered)}"
            )

        self._targets = ordered
        self._default_name = default_name

    @property
    def default_name(self) -> str:
        return self._default_name

    @property
    def default(self) -> TargetConfig:
        return self._targets[self._default_name]

    def names(self) -> list[str]:
        """Target names in configuration order."""
        return list(self._targets)

    def get(self, name: str) -> TargetConfig | None:
        return self._targets.get(name)

    def require(self, name: str) -> TargetConfig:
        """Return the named target or raise an error listing what exists."""
        target = self._targets.get(name)
        if target is None:
            raise KeyError(f"unknown target {name!r}; available targets: {sorted(self._targets)}")
        return target

    def __contains__(self, name: object) -> bool:
        return name in self._targets

    def __len__(self) -> int:
        return len(self._targets)

    def __iter__(self):
        """Iterate target names, following the mapping convention."""
        return iter(self._targets)

    def public_view(self) -> list[dict[str, Any]]:
        """Safe metadata for every target — never credential material."""
        return [
            {
                "name": name,
                "url": _strip_userinfo(target.url),
                "auth_type": target.auth.type,
                "has_credentials": target.auth.has_credentials,
                "tls_verify": target.tls_verify,
                "timeout_connect": target.timeout_connect,
                "timeout_read": target.timeout_read,
                "policy_profile": target.policy_profile,
                "is_default": name == self._default_name,
            }
            for name, target in self._targets.items()
        ]

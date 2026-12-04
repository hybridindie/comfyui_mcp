"""Configuration management with YAML file + environment variable overrides."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from comfyui_mcp.policy import PAID_NODE_CLASSES, PolicyProfile
from comfyui_mcp.targets import TargetConfig, TargetRegistry

_logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

_DEFAULT_CONFIG_PATH = Path.home() / ".comfyui-mcp" / "config.yaml"

# Used when the legacy ``comfyui.url`` is empty or was never validated (for
# example when settings are built with ``model_construct``); the historical
# fallback for an unset URL is the local ComfyUI instance.
_DEFAULT_TARGET_URL = "http://127.0.0.1:8188"

_DEFAULT_DANGEROUS_NODES = [
    # Code execution — shell, eval, exec
    "Terminal",  # comfyui-colab: shell via subprocess
    "interpreter_tool",  # comfyui_LLM_party: exec/eval
    "interpreter_function",  # comfyui_LLM_party: exec/eval
    "KY_Eval_Python",  # ComfyUI-KYNode: exec Python
    "CustomScriptNumpy",  # ComfyUI-FuncAsTexture-CoiiNode: exec formula
    "Equation1param _O",  # QualityOfLifeSuit_Omar92: raw eval
    "Equation2params _O",  # QualityOfLifeSuit_Omar92: raw eval
    "Evaluate Integers",  # efficiency-nodes-comfyui: simpleeval
    "Evaluate Floats",  # efficiency-nodes-comfyui: simpleeval
    "Evaluate Strings",  # efficiency-nodes-comfyui: simpleeval
    "Simple Eval Examples",  # efficiency-nodes-comfyui: simpleeval
    # Network access — arbitrary HTTP requests
    "Image Send HTTP",  # was-node-suite: arbitrary HTTP
    "Get Request Node",  # ComfyUI-RequestNodes: HTTP GET
    "Post Request Node",  # ComfyUI-RequestNodes: HTTP POST
    "Form Post Request Node",  # ComfyUI-RequestNodes: HTTP POST
    "Rest Api Node",  # ComfyUI-RequestNodes: REST calls
    # Filesystem access — read/write arbitrary paths
    "Load Text File",  # was-node-suite: reads arbitrary files
    "Save Text File",  # was-node-suite: writes arbitrary files
    "Text Load Line From File",  # was-node-suite: reads arbitrary files
    "Video Dump Frames",  # was-node-suite: reads/writes arbitrary paths
    "Create Morph Image from Path",  # was-node-suite: reads arbitrary paths
    "Create Video from Path",  # was-node-suite: reads/writes arbitrary paths
    "Export API",  # was-node-suite: writes to arbitrary paths
    "saveTextToFile _O",  # QualityOfLifeSuit_Omar92: writes arbitrary files
    # Billable cloud API nodes are shared with the policy evaluator.
    *PAID_NODE_CLASSES,
]

_DEFAULT_ALLOWED_EXTENSIONS = [".png", ".jpg", ".jpeg", ".webp", ".gif", ".json"]
_DEFAULT_ALLOWED_MEDIA_EXTENSIONS = [
    ".mp4",
    ".webm",
    ".mov",
    ".mkv",
    ".avi",
    ".m4v",
    ".mpg",
    ".mpeg",
    ".mp3",
    ".wav",
    ".flac",
    ".ogg",
    ".m4a",
    ".aac",
    ".opus",
]
_DEFAULT_ALLOWED_DOWNLOAD_DOMAINS = ["huggingface.co", "civitai.com"]
_DEFAULT_ALLOWED_MODEL_EXTENSIONS = [".safetensors", ".ckpt", ".pt", ".pth", ".bin"]


class ComfyUISettings(BaseModel):
    # A malformed URL can carry ``user:password@host`` userinfo; never echo the
    # raw input in a validation error.
    model_config = ConfigDict(hide_input_in_errors=True)

    url: str = "http://127.0.0.1:8188"
    external_url: str | None = None
    tls_verify: bool = True
    timeout_connect: int = 30
    timeout_read: int = 300

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        parsed = urlparse(v)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("URL must use http or https")
        if not parsed.netloc:
            raise ValueError("URL must have a valid host")
        return v

    @field_validator("external_url")
    @classmethod
    def validate_external_url(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        return cls.validate_url(v)

    @field_validator("tls_verify")
    @classmethod
    def warn_tls_disabled(cls, v: bool) -> bool:
        if not v:
            _logger.warning(
                "TLS verification disabled — connections are vulnerable to MITM attacks. "
                "Only use for local development.",
            )
        return v


class ToolsSettings(BaseModel):
    """Tool-surface profile (issue #212).

    ``full`` exposes every registered tool. ``core`` exposes the generation,
    jobs, files, and discovery loop and hides the niche/destructive surface
    (history, settings, downloads, node packs, subgraphs, presets). Hidden
    tools are not listed and cannot be called by name.
    """

    profile: Literal["full", "core"] = "full"


class SecurityPolicySettings(BaseModel):
    """Declarative workflow policy (issue #211).

    ``deny_nodes``, ``max_nodes`` and ``allowed_model_folders`` hard-block in
    enforce mode (and warn in audit mode). ``warn_nodes`` adds class types to
    the warning set. ``on_warning`` decides what an enforce-mode warning means:
    ``elicit`` asks (default), ``block`` refuses (headless CI), ``allow`` logs
    and proceeds.
    """

    model_config = ConfigDict(extra="forbid")

    deny_nodes: list[str] = []
    warn_nodes: list[str] = []
    on_warning: Literal["elicit", "block", "allow"] = "elicit"
    max_nodes: int = 0
    allowed_model_folders: list[str] = []

    @field_validator("max_nodes")
    @classmethod
    def non_negative_max_nodes(cls, v: int) -> int:
        if v < 0:
            raise ValueError("security.policy.max_nodes must be >= 0 (0 disables)")
        return v


class SecuritySettings(BaseModel):
    mode: Literal["audit", "enforce"] = "audit"
    allowed_nodes: list[str] = []
    policy: SecurityPolicySettings = Field(default_factory=SecurityPolicySettings)
    dangerous_nodes: list[str] = list(_DEFAULT_DANGEROUS_NODES)
    max_upload_size_mb: int = 50
    allowed_extensions: list[str] = list(_DEFAULT_ALLOWED_EXTENSIONS)
    allowed_media_extensions: list[str] = list(_DEFAULT_ALLOWED_MEDIA_EXTENSIONS)
    allowed_download_domains: list[str] = list(_DEFAULT_ALLOWED_DOWNLOAD_DOMAINS)
    allowed_model_extensions: list[str] = list(_DEFAULT_ALLOWED_MODEL_EXTENSIONS)
    # Named policy profiles. When omitted, a ``default`` profile is
    # synthesised from ``mode`` and ``allowed_nodes`` above so existing
    # configurations keep their behaviour.
    profiles: dict[str, PolicyProfile] = Field(default_factory=dict)
    default_profile: str = "default"

    @field_validator("max_upload_size_mb")
    @classmethod
    def validate_max_upload_size(cls, v: int) -> int:
        if v < 1:
            raise ValueError("max_upload_size_mb must be at least 1")
        if v > 500:
            raise ValueError("max_upload_size_mb must not exceed 500")
        return v

    @model_validator(mode="after")
    def materialise_profiles(self) -> SecuritySettings:
        """Fill profile names and synthesise a legacy ``default`` profile."""
        if not self.profiles:
            self.profiles = {
                "default": PolicyProfile(
                    name="default",
                    mode=self.mode,
                    allowed_nodes=list(self.allowed_nodes),
                    # Legacy security never denied paid nodes on its own; the
                    # allowlist and inspector decided what ran.
                    allow_paid_nodes=True,
                    max_upload_size_mb=self.max_upload_size_mb,
                )
            }
        else:
            materialised: dict[str, PolicyProfile] = {}
            for key, profile in self.profiles.items():
                name = profile.name or key
                if name != key:
                    raise ValueError(
                        f"profile {key!r} declares name {profile.name!r}; "
                        "the map key and name must match"
                    )
                materialised[key] = profile.model_copy(update={"name": name})
            self.profiles = materialised

        if self.default_profile not in self.profiles:
            raise ValueError(
                f"default_profile {self.default_profile!r} is not in profiles: "
                f"{sorted(self.profiles)}"
            )
        return self


class ModelSearchSettings(BaseModel):
    huggingface_token: str = Field(default="", repr=False)
    civitai_api_key: str = Field(default="", repr=False)
    max_search_results: int = 10


class RateLimitSettings(BaseModel):
    workflow: int = 10
    generation: int = 10
    file_ops: int = 30
    read_only: int = 60


class LoggingSettings(BaseModel):
    audit_file: str = "~/.comfyui-mcp/audit.log"
    # Rotate the live audit file at this size; 0 disables rotation.
    max_bytes: int = 10 * 1024 * 1024
    # Number of rotated files to keep (audit.log.1 … audit.log.N); 0 truncates.
    backup_count: int = 5

    @field_validator("max_bytes")
    @classmethod
    def non_negative_max_bytes(cls, v: int) -> int:
        if v < 0:
            raise ValueError("logging.max_bytes must be >= 0")
        return v

    @field_validator("backup_count")
    @classmethod
    def non_negative_backup_count(cls, v: int) -> int:
        if v < 0:
            raise ValueError("logging.backup_count must be >= 0")
        return v


class RemoteAuthSettings(BaseModel):
    """Static bearer-token auth for the Streamable HTTP transport.

    ``tokens`` maps an identity label to the *name* of the environment variable
    holding that identity's token. Secrets stay in the environment; the YAML
    never contains one. The resolved identity is recorded in the audit trail and
    keys per-identity rate-limit buckets.
    """

    enabled: bool = False
    tokens: dict[str, str] = Field(default_factory=lambda: {"default": "COMFYUI_MCP_HTTP_TOKEN"})


class RemoteTransportSettings(BaseModel):
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8080
    allow_unauthenticated: bool = False
    auth: RemoteAuthSettings = Field(default_factory=RemoteAuthSettings)

    @field_validator("host")
    @classmethod
    def warn_non_localhost(cls, v: str) -> str:
        if v not in _LOOPBACK_HOSTS:
            _logger.warning(
                "Streamable HTTP transport binding to %s — enable "
                "transport.remote.auth (recommended) or allow_unauthenticated "
                "and put it behind authenticated TLS.",
                v,
            )
        return v

    @model_validator(mode="after")
    def require_auth_for_public_bind(self) -> RemoteTransportSettings:
        if not self.enabled:
            return self
        if (
            self.host not in _LOOPBACK_HOSTS
            and not self.auth.enabled
            and not self.allow_unauthenticated
        ):
            raise ValueError(
                "transport.remote.host is not a loopback address; enable "
                "transport.remote.auth or set transport.remote.allow_unauthenticated=true "
                "(not recommended)"
            )
        if self.auth.enabled and not self.auth.tokens:
            raise ValueError(
                "transport.remote.auth.enabled requires at least one "
                "identity: ENV_VAR entry under transport.remote.auth.tokens"
            )
        return self


class TransportSettings(BaseModel):
    remote: RemoteTransportSettings = RemoteTransportSettings()


class TasksSettings(BaseModel):
    """Background task settings (Phase 6). Opt-in — disabled by default.

    Background tasks are most valuable for the HTTP/remote transport where
    long-running workflows can return a task handle immediately instead of
    holding the request open. stdio single-user mode gains little.
    """

    enabled: bool = False
    # Backend URL: "memory://" (default, ephemeral, single-process) or
    # "redis://host:port/db" (persistent, horizontally scalable).
    backend_url: str = "memory://"


class Settings(BaseModel):
    # Pydantic's ``hide_input_in_errors`` is per-model, so a nested
    # ``TargetConfig``/``TargetAuth`` failure is re-rendered at this level with
    # its raw input unless ``Settings`` sets it too. Keep credentials out of
    # any ValidationError raised on the startup path.
    model_config = ConfigDict(hide_input_in_errors=True)

    comfyui: ComfyUISettings = ComfyUISettings()
    security: SecuritySettings = SecuritySettings()
    rate_limits: RateLimitSettings = RateLimitSettings()
    logging: LoggingSettings = LoggingSettings()
    transport: TransportSettings = TransportSettings()
    model_search: ModelSearchSettings = ModelSearchSettings()
    tools: ToolsSettings = ToolsSettings()
    tasks: TasksSettings = TasksSettings()
    # Named ComfyUI targets. When omitted, the legacy ``comfyui`` block is
    # synthesised as the implicit ``default`` target.
    targets: dict[str, TargetConfig] = Field(default_factory=dict)
    targets_default: str = "default"

    @model_validator(mode="after")
    def materialise_targets(self) -> Settings:
        """Synthesise or validate the target map and its default."""
        if not self.targets:
            # ``comfyui`` may have been built with ``model_construct`` (or
            # carry an empty URL), so tolerate an unvalidated value here and
            # fall back to the historical local default.
            self.targets = {
                "default": TargetConfig(
                    name="default",
                    url=self.comfyui.url or _DEFAULT_TARGET_URL,
                    tls_verify=self.comfyui.tls_verify,
                    timeout_connect=self.comfyui.timeout_connect,
                    timeout_read=self.comfyui.timeout_read,
                )
            }
        else:
            materialised: dict[str, TargetConfig] = {}
            for key, target in self.targets.items():
                name = target.name or key
                if name != key:
                    raise ValueError(
                        f"target {key!r} declares name {target.name!r}; "
                        "the map key and name must match"
                    )
                materialised[key] = target.model_copy(update={"name": name})
            self.targets = materialised

        # An explicitly configured ``targets_default`` must survive even when
        # ``targets`` is omitted: the synthesised map only contains
        # ``default``, so a stale name is a configuration error rather than a
        # value to silently overwrite.
        if self.targets_default not in self.targets:
            raise ValueError(
                f"targets_default {self.targets_default!r} is not in targets: "
                f"{sorted(self.targets)}; set targets_default to one of those "
                "names or add the missing target to the targets map"
            )

        # COMFYUI_URL always wins for the default target, even when an explicit
        # ``targets`` block is configured, matching the legacy ``comfyui.url``
        # override. The sibling legacy env vars follow the same precedence so
        # a single-target deployment can still tune TLS and timeouts without
        # duplicating them under ``targets``.
        env_overrides: dict[str, object] = {}
        env_url = os.environ.get("COMFYUI_URL")
        if env_url:
            env_overrides["url"] = env_url
        env_tls_verify = os.environ.get("COMFYUI_TLS_VERIFY")
        if env_tls_verify is not None:
            env_overrides["tls_verify"] = env_tls_verify.lower() in ("true", "1", "yes")
        for env_var, field in (
            ("COMFYUI_TIMEOUT_CONNECT", "timeout_connect"),
            ("COMFYUI_TIMEOUT_READ", "timeout_read"),
        ):
            raw = os.environ.get(env_var)
            if raw is not None:
                env_overrides[field] = int(raw)

        if env_overrides:
            default = self.targets[self.targets_default]
            validated = TargetConfig.model_validate({**default.model_dump(), **env_overrides})
            # ``model_dump()`` includes defaulted fields, so re-validation would
            # mark every field explicit — including ``policy_profile``. Restore
            # the original explicitness (plus the fields the env actually set)
            # so a legacy ``security.default_profile`` is not silently
            # downgraded to the target model's ``"default"``.
            validated.__pydantic_fields_set__ = default.model_fields_set | set(env_overrides)
            self.targets[self.targets_default] = validated

        # A target binds a named profile only when the operator sets one;
        # otherwise the server's ``security.default_profile`` applies (see
        # ``PolicyMiddleware._profile_for_current_target``). Validate the
        # explicit bindings so a typo fails at load time instead of on the
        # first policy evaluation.
        for target_name, target in self.targets.items():
            if (
                "policy_profile" in target.model_fields_set
                and target.policy_profile not in self.security.profiles
            ):
                raise ValueError(
                    f"target {target_name!r} references unknown policy_profile "
                    f"{target.policy_profile!r}; available profiles: "
                    f"{sorted(self.security.profiles)}"
                )
        return self

    @property
    def target_registry(self) -> TargetRegistry:
        """The validated registry for the configured targets."""
        return TargetRegistry(self.targets, self.targets_default)


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of keeping the last."""

    def construct_mapping(self, node, deep: bool = False):
        if isinstance(node, yaml.MappingNode):
            # Detect duplicate keys among the mapping's *explicit* keys before
            # merge keys (``<<``) are flattened in. PyYAML appends anchored
            # overrides after the merge key, so an anchor plus an explicit
            # override is legal YAML and must not be reported as a duplicate.
            seen: set = set()
            for key_node, _value_node in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                key = self.construct_object(key_node, deep=deep)
                if key in seen:
                    raise ValueError(f"duplicate key {key!r} in YAML configuration")
                seen.add(key)
            self.flatten_mapping(node)

        mapping: dict = {}
        for key_node, value_node in node.value:
            # ``flatten_mapping`` prepends merged keys, so explicit keys appear
            # later and win. Do not treat that override as a duplicate.
            key = self.construct_object(key_node, deep=deep)
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _apply_env_overrides(data: dict) -> dict:
    """Apply environment variable overrides."""
    env_map = {
        "COMFYUI_URL": ("comfyui", "url"),
        "COMFYUI_EXTERNAL_URL": ("comfyui", "external_url"),
        "COMFYUI_TLS_VERIFY": ("comfyui", "tls_verify"),
        "COMFYUI_TIMEOUT_CONNECT": ("comfyui", "timeout_connect"),
        "COMFYUI_TIMEOUT_READ": ("comfyui", "timeout_read"),
        "COMFYUI_SECURITY_MODE": ("security", "mode"),
        "COMFYUI_AUDIT_FILE": ("logging", "audit_file"),
        "COMFYUI_AUDIT_MAX_BYTES": ("logging", "max_bytes"),
        "COMFYUI_AUDIT_BACKUP_COUNT": ("logging", "backup_count"),
        "COMFYUI_HUGGINGFACE_TOKEN": ("model_search", "huggingface_token"),
        "COMFYUI_CIVITAI_API_KEY": ("model_search", "civitai_api_key"),
        "COMFYUI_MAX_SEARCH_RESULTS": ("model_search", "max_search_results"),
        "COMFYUI_ALLOWED_DOWNLOAD_DOMAINS": ("security", "allowed_download_domains"),
        "COMFYUI_ALLOWED_MEDIA_EXTENSIONS": ("security", "allowed_media_extensions"),
        "COMFYUI_TOOLS_PROFILE": ("tools", "profile"),
        "COMFYUI_TASKS_ENABLED": ("tasks", "enabled"),
        "COMFYUI_TASKS_BACKEND_URL": ("tasks", "backend_url"),
    }
    for env_var, path in env_map.items():
        value = os.environ.get(env_var)
        if value is not None:
            section, key = path
            if section not in data:
                data[section] = {}
            if key in (
                "timeout_connect",
                "timeout_read",
                "max_search_results",
                "max_bytes",
                "backup_count",
            ):
                data[section][key] = int(value)
            elif key in ("tls_verify", "enabled"):
                data[section][key] = value.lower() in ("true", "1", "yes")
            elif key in ("allowed_download_domains", "allowed_media_extensions"):
                data[section][key] = [d.strip() for d in value.split(",") if d.strip()]
            else:
                data[section][key] = value

    # Transport auth is three levels deep, so it is handled separately rather
    # than widening env_map for every two-level entry.
    auth_enabled = os.environ.get("COMFYUI_HTTP_AUTH_ENABLED")
    allow_unauth = os.environ.get("COMFYUI_ALLOW_UNAUTHENTICATED_HTTP")
    if auth_enabled is not None or allow_unauth is not None:
        transport = data.setdefault("transport", {}).setdefault("remote", {})
        if auth_enabled is not None:
            transport.setdefault("auth", {})["enabled"] = auth_enabled.lower() in (
                "true",
                "1",
                "yes",
            )
        if allow_unauth is not None:
            transport["allow_unauthenticated"] = allow_unauth.lower() in (
                "true",
                "1",
                "yes",
            )
    return data


def load_settings(config_path: Path | None = None) -> Settings:
    """Load settings from YAML file with environment variable overrides."""
    path = config_path or _DEFAULT_CONFIG_PATH
    data: dict = {}

    if path.exists():
        with open(path, encoding="utf-8") as f:
            loaded = yaml.load(f, Loader=_UniqueKeyLoader)  # noqa: S506 — SafeLoader subclass
            if isinstance(loaded, dict):
                data = loaded

    data = _apply_env_overrides(data)
    return Settings(**data)

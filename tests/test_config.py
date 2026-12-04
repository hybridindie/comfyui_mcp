"""Tests for configuration loading."""

from pathlib import Path

import pytest
import yaml

from comfyui_mcp.config import (
    ComfyUISettings,
    ModelSearchSettings,
    SecuritySettings,
    Settings,
    _apply_env_overrides,
    load_settings,
)


class TestSettingsDefaults:
    def test_default_comfyui_url(self):
        s = Settings()
        assert s.comfyui.url == "http://127.0.0.1:8188"

    def test_default_comfyui_external_url(self):
        s = Settings()
        assert s.comfyui.external_url is None

    def test_default_security_mode(self):
        s = Settings()
        assert s.security.mode == "audit"

    def test_default_rate_limits(self):
        s = Settings()
        assert s.rate_limits.workflow == 10
        assert s.rate_limits.read_only == 60

    def test_default_transport_remote_disabled(self):
        s = Settings()
        assert s.transport.remote.enabled is False

    def test_dangerous_nodes_default(self):
        s = Settings()
        assert len(s.security.dangerous_nodes) > 0

    def test_allowed_extensions_default(self):
        s = Settings()
        assert ".png" in s.security.allowed_extensions
        assert ".mp4" not in s.security.allowed_extensions

    def test_allowed_media_extensions_default(self):
        s = Settings()
        assert ".mp4" in s.security.allowed_media_extensions
        assert ".mp3" in s.security.allowed_media_extensions
        assert ".png" not in s.security.allowed_media_extensions


class TestSettingsFromYAML:
    def test_load_from_yaml(self, tmp_path):
        config = {
            "comfyui": {
                "url": "https://gpu-server:8188",
                "external_url": "https://comfy.example.com/comfyui",
            },
            "security": {"mode": "enforce"},
        }
        config_file = tmp_path / "config.yaml"
        config_file.write_text(yaml.dump(config))

        settings = load_settings(config_path=config_file)
        assert settings.comfyui.url == "https://gpu-server:8188"
        assert settings.comfyui.external_url == "https://comfy.example.com/comfyui"
        assert settings.security.mode == "enforce"

    def test_missing_yaml_uses_defaults(self, tmp_path):
        settings = load_settings(config_path=tmp_path / "nonexistent.yaml")
        assert settings.comfyui.url == "http://127.0.0.1:8188"

    def test_duplicate_yaml_keys_are_rejected(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            "targets:\n"
            "  default:\n"
            "    url: http://first:8188\n"
            "  default:\n"
            "    url: http://second:8188\n"
        )

        with pytest.raises(ValueError, match="duplicate key 'default'"):
            load_settings(config_path=config_file)

    def test_yaml_merge_key_override_is_allowed(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            "base: &base\n"
            "  url: http://anchor:8188\n"
            "  timeout_read: 600\n"
            "targets:\n"
            "  default:\n"
            "    <<: *base\n"
            "    url: http://override:8188\n"
        )

        settings = load_settings(config_path=config_file)

        target = settings.targets["default"]
        assert target.url == "http://override:8188"
        assert target.timeout_read == 600


class TestSettingsEnvOverrides:
    def test_env_overrides_url(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_URL", "https://env-server:8188")
        settings = load_settings()
        assert settings.comfyui.url == "https://env-server:8188"

    def test_env_overrides_external_url(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_EXTERNAL_URL", "https://comfy.example.com")
        settings = load_settings()
        assert settings.comfyui.external_url == "https://comfy.example.com"

    def test_env_overrides_security_mode(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_SECURITY_MODE", "enforce")
        settings = load_settings()
        assert settings.security.mode == "enforce"


class TestSecurityModeValidation:
    def test_invalid_mode_rejected(self):
        with pytest.raises(ValueError):
            SecuritySettings(mode="invalid")

    def test_enforce_mode_accepted(self):
        s = SecuritySettings(mode="enforce")
        assert s.mode == "enforce"


class TestModelSearchSettings:
    def test_default_values(self):
        s = ModelSearchSettings()
        assert s.huggingface_token == ""
        assert s.civitai_api_key == ""
        assert s.max_search_results == 10

    def test_custom_values(self):
        s = ModelSearchSettings(
            huggingface_token="hf_xxx",
            civitai_api_key="civ_yyy",
            max_search_results=5,
        )
        assert s.huggingface_token == "hf_xxx"  # noqa: S105
        assert s.civitai_api_key == "civ_yyy"
        assert s.max_search_results == 5


class TestDownloadSecuritySettings:
    def test_default_allowed_download_domains(self):
        s = SecuritySettings()
        assert "huggingface.co" in s.allowed_download_domains
        assert "civitai.com" in s.allowed_download_domains

    def test_default_allowed_model_extensions(self):
        s = SecuritySettings()
        assert ".safetensors" in s.allowed_model_extensions
        assert ".ckpt" in s.allowed_model_extensions
        assert ".pt" in s.allowed_model_extensions
        assert ".pth" in s.allowed_model_extensions
        assert ".bin" in s.allowed_model_extensions

    def test_custom_download_domains(self):
        s = SecuritySettings(allowed_download_domains=["example.com"])
        assert s.allowed_download_domains == ["example.com"]


class TestModelSearchEnvOverrides:
    def test_huggingface_token_env(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_HUGGINGFACE_TOKEN", "hf_test123")
        data = _apply_env_overrides({})
        assert data["model_search"]["huggingface_token"] == "hf_test123"  # noqa: S105

    def test_civitai_api_key_env(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_CIVITAI_API_KEY", "civ_test456")
        data = _apply_env_overrides({})
        assert data["model_search"]["civitai_api_key"] == "civ_test456"

    def test_max_search_results_env(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_MAX_SEARCH_RESULTS", "20")
        data = _apply_env_overrides({})
        assert data["model_search"]["max_search_results"] == 20

    def test_allowed_download_domains_env(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_ALLOWED_DOWNLOAD_DOMAINS", "example.com,other.com")
        data = _apply_env_overrides({})
        assert data["security"]["allowed_download_domains"] == ["example.com", "other.com"]

    def test_allowed_media_extensions_env(self, monkeypatch):
        monkeypatch.setenv("COMFYUI_ALLOWED_MEDIA_EXTENSIONS", ".mp4, .mkv")
        data = _apply_env_overrides({})
        assert data["security"]["allowed_media_extensions"] == [".mp4", ".mkv"]


class TestSecurityProfiles:
    def test_default_settings_synthesise_audit_default_profile(self):
        s = Settings()

        assert s.security.default_profile == "default"
        assert set(s.security.profiles) == {"default"}
        profile = s.security.profiles["default"]
        assert profile.name == "default"
        assert profile.mode == "audit"
        assert profile.allowed_nodes == []
        assert profile.denied_nodes == []
        assert profile.require_approval_nodes == []
        assert profile.allow_paid_nodes is True
        assert profile.max_upload_size_mb == 50

    def test_default_profile_reproduces_legacy_mode_and_allowlist(self):
        s = SecuritySettings(
            mode="enforce",
            allowed_nodes=["KSampler"],
            max_upload_size_mb=80,
        )

        profile = s.profiles["default"]
        assert profile.mode == "enforce"
        assert profile.allowed_nodes == ["KSampler"]
        assert profile.max_upload_size_mb == 80

    def test_load_legacy_yaml_synthesises_default_profile(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "security": {
                        "mode": "enforce",
                        "allowed_nodes": ["KSampler", "SaveImage"],
                    }
                }
            )
        )

        settings = load_settings(config_path=config_file)

        assert settings.security.mode == "enforce"
        assert settings.security.default_profile == "default"
        profile = settings.security.profiles["default"]
        assert profile.mode == "enforce"
        assert profile.allowed_nodes == ["KSampler", "SaveImage"]
        assert profile.name == "default"

    def test_explicit_profiles_are_preserved(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "security": {
                        "default_profile": "strict",
                        "profiles": {
                            "strict": {
                                "mode": "enforce",
                                "allowed_nodes": ["KSampler"],
                                "denied_nodes": ["Terminal"],
                                "allow_paid_nodes": False,
                                "max_upload_size_mb": 25,
                            }
                        },
                    }
                }
            )
        )

        settings = load_settings(config_path=config_file)

        profile = settings.security.profiles["strict"]
        assert settings.security.default_profile == "strict"
        assert profile.name == "strict"
        assert profile.mode == "enforce"
        assert profile.allowed_nodes == ["KSampler"]
        assert profile.denied_nodes == ["Terminal"]
        assert profile.allow_paid_nodes is False
        assert profile.max_upload_size_mb == 25

    def test_profile_name_defaults_to_map_key(self):
        s = SecuritySettings(
            profiles={"locked": {"mode": "enforce"}},
            default_profile="locked",
        )

        assert s.profiles["locked"].name == "locked"

    def test_unknown_default_profile_is_rejected(self):
        with pytest.raises(ValueError, match="default_profile"):
            SecuritySettings(profiles={"locked": {"mode": "enforce"}})

    def test_profile_name_must_match_map_key(self):
        with pytest.raises(ValueError, match="must match"):
            SecuritySettings(
                profiles={"locked": {"name": "other", "mode": "enforce"}},
                default_profile="locked",
            )

    def test_example_config_loads(self):
        example = Path(__file__).resolve().parents[1] / "config.example.yaml"

        settings = load_settings(config_path=example)

        assert "default" in settings.security.profiles

    def test_example_config_loads_default_target(self):
        example = Path(__file__).resolve().parents[1] / "config.example.yaml"

        settings = load_settings(config_path=example)

        assert "default" in settings.targets
        assert settings.targets_default == "default"


class TestLegacyTargetSynthesis:
    def test_default_settings_synthesise_default_target(self):
        settings = Settings()

        assert settings.targets_default == "default"
        assert list(settings.targets) == ["default"]
        target = settings.targets["default"]
        assert target.name == "default"
        assert target.url == settings.comfyui.url
        assert target.tls_verify == settings.comfyui.tls_verify
        assert target.timeout_connect == settings.comfyui.timeout_connect
        assert target.timeout_read == settings.comfyui.timeout_read
        assert target.policy_profile == "default"

    def test_legacy_yaml_values_reach_default_target(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "comfyui": {
                        "url": "https://gpu-server:8188",
                        "tls_verify": False,
                        "timeout_connect": 5,
                        "timeout_read": 120,
                    }
                }
            )
        )

        settings = load_settings(config_path=config_file)

        target = settings.targets["default"]
        assert target.url == "https://gpu-server:8188"
        assert target.tls_verify is False
        assert target.timeout_connect == 5
        assert target.timeout_read == 120
        assert settings.target_registry.default.url == "https://gpu-server:8188"

    def test_explicit_targets_default_is_kept_without_targets(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(yaml.dump({"targets_default": "default"}))

        settings = load_settings(config_path=config_file)

        assert settings.targets_default == "default"
        assert settings.targets["default"].name == "default"

    def test_stale_targets_default_without_targets_is_rejected(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(yaml.dump({"targets_default": "render"}))

        with pytest.raises(ValueError, match=r"targets_default 'render'.*not in targets"):
            load_settings(config_path=config_file)

    def test_empty_legacy_url_falls_back_to_local_default(self):
        settings = Settings(comfyui=ComfyUISettings.model_construct(url="", external_url=None))

        assert settings.targets["default"].url == "http://127.0.0.1:8188"
        assert settings.target_registry.default.url == "http://127.0.0.1:8188"

    def test_env_url_overrides_default_target(self, tmp_path, monkeypatch):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(yaml.dump({"comfyui": {"url": "http://file-server:8188"}}))
        monkeypatch.setenv("COMFYUI_URL", "https://env-server:8188")

        settings = load_settings(config_path=config_file)

        assert settings.comfyui.url == "https://env-server:8188"
        assert settings.targets["default"].url == "https://env-server:8188"

    def test_env_tls_and_timeouts_apply_to_explicit_default_target(self, tmp_path, monkeypatch):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets_default": "render",
                    "targets": {
                        "local": {"url": "http://127.0.0.1:8188"},
                        "render": {"url": "https://render.example.com"},
                    },
                }
            )
        )
        monkeypatch.setenv("COMFYUI_TLS_VERIFY", "false")
        monkeypatch.setenv("COMFYUI_TIMEOUT_CONNECT", "7")
        monkeypatch.setenv("COMFYUI_TIMEOUT_READ", "111")

        settings = load_settings(config_path=config_file)

        render = settings.targets["render"]
        assert render.tls_verify is False
        assert render.timeout_connect == 7
        assert render.timeout_read == 111
        # Non-default targets are untouched.
        local = settings.targets["local"]
        assert local.tls_verify is True
        assert local.timeout_connect == 30
        assert local.timeout_read == 300

    def test_env_url_overrides_default_target_with_explicit_targets(self, tmp_path, monkeypatch):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets_default": "render",
                    "targets": {
                        "local": {"url": "http://127.0.0.1:8188"},
                        "render": {"url": "https://render.example.com"},
                    },
                }
            )
        )
        monkeypatch.setenv("COMFYUI_URL", "https://env-server:8188")

        settings = load_settings(config_path=config_file)

        assert settings.targets["render"].url == "https://env-server:8188"
        assert settings.targets["local"].url == "http://127.0.0.1:8188"
        assert settings.target_registry.default.url == "https://env-server:8188"


class TestMultiTargetSettings:
    def test_multiple_targets_load(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets_default": "render",
                    "targets": {
                        "local": {
                            "url": "http://127.0.0.1:8188",
                        },
                        "render": {
                            "url": "https://render.example.com",
                            "tls_verify": False,
                            "timeout_read": 600,
                            "policy_profile": "strict",
                            "auth": {"type": "bearer", "token": "render-token"},
                        },
                    },
                    "security": {
                        "default_profile": "strict",
                        "profiles": {"strict": {"mode": "enforce"}},
                    },
                }
            )
        )

        settings = load_settings(config_path=config_file)

        assert settings.targets_default == "render"
        assert settings.target_registry.names() == ["local", "render"]
        assert settings.targets["local"].policy_profile == "default"
        render = settings.targets["render"]
        assert render.policy_profile == "strict"
        assert render.auth.type == "bearer"
        assert "render-token" not in repr(settings.target_registry.public_view())

    def test_target_policy_profile_must_exist(self):
        with pytest.raises(
            ValueError,
            match=r"target 'render' references unknown policy_profile 'missing'",
        ):
            Settings(
                targets={
                    "render": {
                        "url": "https://render.example.com",
                        "policy_profile": "missing",
                    }
                },
                targets_default="render",
            )

    def test_target_policy_profile_matches_configured_profile(self):
        settings = Settings(
            security=SecuritySettings(
                profiles={"strict": {"mode": "enforce"}},
                default_profile="strict",
            ),
            targets={
                "render": {
                    "url": "https://render.example.com",
                    "policy_profile": "strict",
                }
            },
            targets_default="render",
        )

        assert settings.targets["render"].policy_profile == "strict"

    def test_implicit_target_profile_falls_back_to_security_default(self):
        settings = Settings(
            security=SecuritySettings(
                profiles={"strict": {"mode": "enforce"}},
                default_profile="strict",
            ),
        )

        # The synthesised target does not pin a profile, so the server default
        # applies even though no profile named "default" exists.
        assert settings.targets["default"].policy_profile == "default"
        assert "policy_profile" not in settings.targets["default"].model_fields_set

    def test_explicit_targets_override_legacy_comfyui_block(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "comfyui": {"url": "http://legacy:8188"},
                    "targets": {
                        "default": {"url": "http://explicit:8188"},
                    },
                }
            )
        )

        settings = load_settings(config_path=config_file)

        assert settings.targets["default"].url == "http://explicit:8188"

    def test_unknown_default_target_is_rejected(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets_default": "missing",
                    "targets": {"local": {"url": "http://127.0.0.1:8188"}},
                }
            )
        )

        with pytest.raises(ValueError, match="targets_default 'missing'"):
            load_settings(config_path=config_file)

    def test_basic_auth_without_username_is_rejected(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets": {
                        "default": {
                            "url": "https://secure.example.com",
                            "auth": {"type": "basic", "password": "secret"},
                        }
                    },
                }
            )
        )

        with pytest.raises(ValueError, match="username"):
            load_settings(config_path=config_file)

    def test_target_name_must_match_map_key(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets": {
                        "default": {
                            "name": "other",
                            "url": "http://127.0.0.1:8188",
                        }
                    },
                }
            )
        )

        with pytest.raises(ValueError, match="must match"):
            load_settings(config_path=config_file)


class TestValidationErrorsDoNotLeakSecrets:
    """Nested validation failures on the startup path must not echo secrets.

    ``hide_input_in_errors`` is per-model, so the leaf models alone are not
    enough: ``Settings`` re-renders a child failure with its raw input unless it
    opts out too.
    """

    def test_load_settings_url_userinfo_is_not_echoed(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets": {
                        "default": {"url": "http://user:sup3rsecret@host:8188"},
                    },
                }
            )
        )

        with pytest.raises(ValueError) as excinfo:
            load_settings(config_path=config_file)

        assert "must not contain credentials" in str(excinfo.value)
        assert "sup3rsecret" not in str(excinfo.value)

    def test_load_settings_basic_auth_password_is_not_echoed(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            yaml.dump(
                {
                    "targets": {
                        "default": {
                            "url": "https://secure.example.com",
                            "auth": {"type": "basic", "password": "sup3rsecret"},
                        },
                    },
                }
            )
        )

        with pytest.raises(ValueError) as excinfo:
            load_settings(config_path=config_file)

        assert "username" in str(excinfo.value)
        assert "sup3rsecret" not in str(excinfo.value)

    def test_settings_targets_url_userinfo_is_not_echoed(self):
        with pytest.raises(ValueError) as excinfo:
            Settings(targets={"default": {"url": "http://user:sup3rsecret@host:8188"}})

        assert "must not contain credentials" in str(excinfo.value)
        assert "sup3rsecret" not in str(excinfo.value)

    def test_settings_targets_basic_auth_password_is_not_echoed(self):
        with pytest.raises(ValueError) as excinfo:
            Settings(
                targets={
                    "default": {
                        "url": "https://secure.example.com",
                        "auth": {"type": "basic", "password": "sup3rsecret"},
                    },
                }
            )

        assert "username" in str(excinfo.value)
        assert "sup3rsecret" not in str(excinfo.value)

    def test_settings_legacy_comfyui_url_userinfo_is_not_echoed(self):
        with pytest.raises(ValueError) as excinfo:
            Settings(comfyui={"url": "ftp://user:sup3rsecret@host:8188"})

        assert "http or https" in str(excinfo.value)
        assert "sup3rsecret" not in str(excinfo.value)

    def test_comfyui_settings_url_userinfo_is_not_echoed(self):
        with pytest.raises(ValueError) as excinfo:
            ComfyUISettings(url="ftp://user:sup3rsecret@host:8188")

        assert "http or https" in str(excinfo.value)
        assert "sup3rsecret" not in str(excinfo.value)

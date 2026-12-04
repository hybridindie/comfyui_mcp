"""Tests for named ComfyUI targets and the target registry."""

import pytest

from comfyui_mcp.targets import TargetAuth, TargetConfig, TargetRegistry


class TestTargetAuth:
    def test_defaults_to_no_auth(self):
        auth = TargetAuth()
        assert auth.type == "none"
        assert auth.token is None
        assert auth.username is None
        assert auth.password is None
        assert auth.has_credentials is False

    def test_bearer_has_credentials(self):
        auth = TargetAuth(type="bearer", token="secret-token")
        assert auth.has_credentials is True

    def test_basic_requires_username(self):
        with pytest.raises(ValueError, match="username") as excinfo:
            TargetAuth(type="basic", password="super-secret-password")
        assert "super-secret-password" not in str(excinfo.value)

    def test_basic_with_username_has_credentials(self):
        auth = TargetAuth(type="basic", username="operator", password="secret")
        assert auth.has_credentials is True

    def test_secrets_are_absent_from_repr(self):
        auth = TargetAuth(
            type="basic",
            username="operator",
            password="super-secret-password",
        )
        rendered = repr(auth)
        assert "super-secret-password" not in rendered
        assert "operator" not in rendered

        bearer = TargetAuth(type="bearer", token="super-secret-token")
        assert "super-secret-token" not in repr(bearer)


class TestTargetConfig:
    def test_defaults(self):
        target = TargetConfig()
        assert target.name == ""
        assert target.url == "http://127.0.0.1:8188"
        assert target.auth.type == "none"
        assert target.tls_verify is True
        assert target.timeout_connect == 30
        assert target.timeout_read == 300
        assert target.policy_profile == "default"

    def test_policy_profile_can_be_bound(self):
        target = TargetConfig(name="render", policy_profile="strict")
        assert target.policy_profile == "strict"

    @pytest.mark.parametrize("url", ["ftp://host:8188", "host:8188", ""])
    def test_non_http_urls_rejected(self, url):
        with pytest.raises(ValueError):
            TargetConfig(name="bad", url=url)

    @pytest.mark.parametrize("url", ["http://host:8188", "https://host"])
    def test_http_urls_accepted(self, url):
        assert TargetConfig(name="ok", url=url).url == url

    @pytest.mark.parametrize(
        "url",
        [
            "https://operator:secret@host:8188",
            "https://operator@host:8188",
            "http://:secret@host:8188",
        ],
    )
    def test_url_userinfo_rejected(self, url):
        with pytest.raises(ValueError, match="credentials") as excinfo:
            TargetConfig(name="leaky", url=url)
        assert "secret" not in str(excinfo.value)


def _targets():
    return [
        TargetConfig(name="local", url="http://127.0.0.1:8188"),
        TargetConfig(
            name="render",
            url="https://render.example.com",
            auth=TargetAuth(type="bearer", token="render-token"),
            policy_profile="strict",
        ),
    ]


class TestTargetRegistry:
    def test_names_are_ordered(self):
        registry = TargetRegistry(_targets(), default_name="local")
        assert registry.names() == ["local", "render"]
        assert len(registry) == 2

    def test_get_and_require(self):
        registry = TargetRegistry(_targets(), default_name="local")
        assert registry.get("render").url == "https://render.example.com"
        assert registry.get("missing") is None
        assert registry.require("local").name == "local"

    def test_iteration_yields_names(self):
        registry = TargetRegistry(_targets(), default_name="local")

        assert list(registry) == registry.names()
        assert "local" in registry
        assert next(iter(registry)) in registry

    def test_require_unknown_lists_available(self):
        registry = TargetRegistry(_targets(), default_name="local")
        with pytest.raises(KeyError, match="local"):
            registry.require("missing")

    def test_default_is_resolved(self):
        registry = TargetRegistry(_targets(), default_name="render")
        assert registry.default_name == "render"
        assert registry.default.name == "render"

    def test_duplicate_names_rejected(self):
        duplicate = [
            TargetConfig(name="local", url="http://127.0.0.1:8188"),
            TargetConfig(name="local", url="http://127.0.0.1:8189"),
        ]
        with pytest.raises(ValueError, match="duplicate target name 'local'"):
            TargetRegistry(duplicate, default_name="local")

    def test_unknown_default_rejected(self):
        with pytest.raises(ValueError, match="default target 'missing'"):
            TargetRegistry(_targets(), default_name="missing")

    def test_empty_registry_rejected(self):
        with pytest.raises(ValueError, match="at least one target"):
            TargetRegistry([], default_name="default")

    def test_name_defaults_to_map_key(self):
        registry = TargetRegistry(
            {"local": TargetConfig(url="http://127.0.0.1:8188")},
            default_name="local",
        )
        assert registry.require("local").name == "local"

    def test_name_mismatching_map_key_rejected(self):
        with pytest.raises(ValueError, match="must match"):
            TargetRegistry(
                {"local": TargetConfig(name="other", url="http://127.0.0.1:8188")},
                default_name="local",
            )

    def test_public_view_strips_url_userinfo(self):
        leaky = TargetConfig(name="leaky", url="https://leaky.example.com").model_copy(
            update={"url": "https://operator:super-secret-password@leaky.example.com"}
        )
        registry = TargetRegistry([leaky], default_name="leaky")

        rendered = repr(registry.public_view())
        assert "operator" not in rendered
        assert "super-secret-password" not in rendered
        assert registry.public_view()[0]["url"] == "https://leaky.example.com"

    def test_public_view_has_no_secrets(self):
        registry = TargetRegistry(_targets(), default_name="local")

        view = registry.public_view()
        rendered = repr(view)

        assert [entry["name"] for entry in view] == ["local", "render"]
        assert view[1]["url"] == "https://render.example.com"
        assert view[1]["auth_type"] == "bearer"
        assert view[1]["has_credentials"] is True
        assert view[1]["policy_profile"] == "strict"
        assert view[0]["is_default"] is True
        assert view[1]["is_default"] is False
        assert "render-token" not in rendered

    def test_public_view_hides_basic_credentials(self):
        registry = TargetRegistry(
            [
                TargetConfig(
                    name="secure",
                    url="https://secure.example.com",
                    auth=TargetAuth(
                        type="basic",
                        username="operator",
                        password="super-secret-password",
                    ),
                )
            ],
            default_name="secure",
        )

        rendered = repr(registry.public_view())
        assert "operator" not in rendered
        assert "super-secret-password" not in rendered

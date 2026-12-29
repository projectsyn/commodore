import pytest

from pathlib import Path

from commodore import refs
from commodore.config import Config

import click


@pytest.fixture
def inventory():
    """
    Setup test inventory
    """

    def _test(target):
        return {
            "accesskey": f"?{{vaultkv:t-tenant/c-cluster/test/{target}-accesskey}}",
            "secretkey": f"?{{vaultkv:t-tenant/c-cluster/test/{target}-secretkey}}",
            "config": "something else",
            "params": {
                "env": [
                    {"key": "envA", "value": "valA"},
                    {"key": "envB", "value": "valB"},
                ],
                "complex": True,
            },
        }

    def _params(target):
        return {
            "_instance": target,
            "test": _test(target),
            "non_component": {
                "password": "?{vaultkv:t-tenant/c-cluster/global/password}",
            },
            "non-component-2": {
                "key1": "value",
                "key2": 42,
            },
            "other_component": {
                "enabled": True,
                "thesecret": "?{vaultkv:t-tenant/c-cluster/other-component/thesecret}",
                "users": ["user1", "user2"],
                "multiref": "?{vaultkv:t-tenant/c-cluster/foo/bar}-?{vaultkv:t-tenant/c-cluster/foo/baz}",
            },
            "kapitan": {
                "secrets": {
                    "vaultkv": {
                        "VAULT_ADDR": "https://vault.example.com",
                        "VAULT_CAPATH": "/etc/ssl/certs/",
                        "VAULT_SKIP_VERIFY": "false",
                        "auth": "token",
                        "engine": "kv-v2",
                        "mount": "clusters/kv",
                    }
                },
            },
        }

    return {
        "cluster": {
            "parameters": _params("cluster"),
        },
        "test-a": {
            "parameters": _params("test-a"),
        },
        "test-b": {
            "parameters": _params("test-b"),
        },
        "other-component": {
            "parameters": _params("other-component"),
        },
    }


def test_update_refs(tmp_path: Path, config: Config, inventory):
    aliases = {
        "other-component": "other-component",
        "test-a": "test",
        "test-b": "test",
    }
    config.register_component_aliases(aliases)

    refs.update_refs(config, aliases, inventory)
    ref_prefix = config.refs_dir / "t-tenant" / "c-cluster"
    expected_refs = [
        Path("other-component/thesecret"),
        Path("test/test-a-accesskey"),
        Path("test/test-a-secretkey"),
        Path("test/test-b-accesskey"),
        Path("test/test-b-secretkey"),
        Path("global/password"),
        Path("foo/bar"),
        Path("foo/baz"),
    ]
    for ref in expected_refs:
        refpath = ref_prefix / ref
        assert refpath.is_file()

    not_expected_refs = [
        Path("test/cluster-accesskey"),
        Path("test/cluster-secretkey"),
        Path("test/other-component-accesskey"),
        Path("test/other-component-secretkey"),
    ]
    for ref in not_expected_refs:
        refpath = ref_prefix / ref
        assert not refpath.exists()


@pytest.mark.parametrize(
    "refpath",
    [
        "/tmp/foo/bar",
        "../foo/bar",
        "sub/../../foo/bar",
        "foo/bar/../../../../",
    ],
)
def test_create_kapitan_ref_escaping_path_raises(
    tmp_path: Path, config: Config, inventory, refpath
):
    rb = refs.RefBuilder(config, inventory)
    r = refs.SecretRef.from_value("foo/bar", f"?{{vaultkv:{refpath}}}")
    error_path = (config.refs_dir / refpath).resolve()
    assert len(r) == 1
    with pytest.raises(click.ClickException) as e:
        r[0].create_kapitan_ref(config.refs_dir, rb.params)

    assert (
        e.value.message
        == "Refs which aren't plain relative paths aren't supported: "
        + f"vaultkv:{refpath} resolves to {error_path}"
    )

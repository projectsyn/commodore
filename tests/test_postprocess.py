"""
Tests for postprocessing
"""

import os
import tempfile

import click
import pytest
import yaml
from pathlib import Path
from textwrap import dedent

from commodore.config import Config
from commodore.component import Component
from commodore.multi_dependency import MultiDependency
from commodore.postprocess import (
    postprocess_components,
    builtin_filters,
    jsonnet as jsonnet_pp,
)
from test_component_template import call_component_new


def _make_builtin_filter(ns, enabled=None, create_namespace="false"):
    f = {
        "filters": [
            {
                "path": "test",
                "type": "builtin",
                "filter": "helm_namespace",
                "filterargs": {
                    "namespace": ns,
                    "create_namespace": create_namespace,
                },
            }
        ]
    }
    if enabled is not None:
        f["filters"][0]["enabled"] = enabled
    return f


def _make_jsonnet_filter(tmp_path, ns, enabled=None, create_namespace=False):
    filter_file = (
        tmp_path / "dependencies" / "test-component" / "postprocess" / "filter.jsonnet"
    )
    os.makedirs(filter_file.parent)
    assert isinstance(create_namespace, bool)

    create_ns_jsonnet = ""
    if create_namespace:
        create_ns_jsonnet = dedent("""
            {
                "00_namespace": {
                    apiVersion: "v1",
                    kind: "Namespace",
                    metadata: {
                        name: params.namespace,
                        // Annotations and labels are added to be consistent with the built in helm_namespace filter
                        // which uses kube.libsonnet to create the namespace.
                        annotations: { },
                        labels: { name: params.namespace },
                    }
                }
            }
            """)

    with open(filter_file, "w") as ff:
        ff.write(dedent("""
                local com = import 'lib/commodore.libjsonnet';
                local inv = com.inventory();
                local params = inv.parameters.test_component;
                local file = std.extVar('output_path') + '/object.yaml';
                local objs = com.yaml_load_all(file);
                local stem(elem) =
                    local elems = std.split(elem, '.');
                    std.join('.', elems[:std.length(elems) - 1]);
                local fixup(objs) = [ obj { metadata+: { namespace: params.namespace }} for obj in objs ];
                {
                    [stem(file)]: fixup(objs),
                }
                """ + create_ns_jsonnet))

    f = {
        "filters": [
            {
                "path": "test",
                "type": "jsonnet",
                "filter": "postprocess/filter.jsonnet",
            }
        ]
    }

    if enabled is not None:
        f["filters"][0]["enabled"] = enabled
    return f


def _make_ns_filter(
    tmp_path, ns, enabled=None, jsonnet=False, create_namespace="false"
):
    if jsonnet:
        return _make_jsonnet_filter(
            tmp_path, ns, enabled=enabled, create_namespace=create_namespace
        )

    return _make_builtin_filter(ns, enabled=enabled, create_namespace=create_namespace)


def _setup(tmp_path, f, alias="test-component"):
    targetdir = tmp_path / "compiled" / alias / "test"
    os.makedirs(targetdir, exist_ok=True)

    libdir = tmp_path / "vendor" / "lib"
    os.makedirs(libdir, exist_ok=True)

    testf = targetdir / "object.yaml"
    with open(testf, "w") as objf:
        obj = {
            "metadata": {
                "name": "test",
                "namespace": "untouched",
            },
            "kind": "Secret",
            "apiVersion": "v1",
            "stringData": {
                "content": "verysecret",
            },
        }
        yaml.dump(obj, objf)

    # Create external pp filter file
    pp_file = (
        tmp_path / "dependencies" / "test-component" / "postprocess" / "filters.yml"
    )
    os.makedirs(pp_file.parent, exist_ok=True)

    config = Config(work_dir=tmp_path)
    cdep = MultiDependency("https://fake.repo.url/", tmp_path / "dependencies")
    component = Component("test-component", dependency=cdep, work_dir=tmp_path)
    if alias != "test-component":
        component.register_alias(alias, "master", cdep)
        os.symlink(component.target_directory, component.alias_directory(alias))
    config.register_component(component)
    aliases = {alias: "test-component"}
    config.register_component_aliases(aliases)
    inventory = {
        alias: {
            "classes": [
                "defaults.test-component",
                "global.common",
                "components.test-component",
            ],
            "parameters": {
                "test_component": {
                    "namespace": "myns",
                },
                "commodore": {
                    "postprocess": f,
                },
            },
        },
    }

    return testf, config, inventory, config.get_components()


def _expected_ns(enabled):
    if enabled is None or enabled:
        return "myns"
    else:
        return "untouched"


@pytest.mark.parametrize("enabled", [None, True, False])
@pytest.mark.parametrize("alias", ["test-component", "component-alias"])
@pytest.mark.parametrize(
    "jsonnet,create_namespace",
    [
        (False, False),
        (False, True),
        (False, "false"),
        (False, "true"),
        # We don't need to test the bool->str conversion of arguments for the custom
        # Jsonnet filter.
        (True, False),
        (True, True),
    ],
)
def test_postprocess_components(
    tmp_path, cli_runner, capsys, enabled, jsonnet, alias, create_namespace
):
    call_component_new(tmp_path, cli_runner)

    f = _make_ns_filter(
        tmp_path,
        "myns",
        enabled=enabled,
        jsonnet=jsonnet,
        create_namespace=create_namespace,
    )

    testf, config, inventory, components = _setup(tmp_path, f, alias=alias)

    postprocess_components(config, inventory, components)

    assert testf.exists()
    expected_ns = _expected_ns(enabled)
    with open(testf) as objf:
        obj = yaml.safe_load(objf)
        assert obj["metadata"]["namespace"] == expected_ns

    create_ns = create_namespace
    if isinstance(create_ns, str):
        create_ns = create_ns == "true"

    if create_ns:
        nsf = testf.parent / "00_namespace.yaml"
        # Namespace should only be created if filter is enabled. Since filters are
        # implicitly enabled, enabled=None should cause the namespace to be created too.
        ns_created = enabled is None or enabled
        assert nsf.exists() == ns_created
        if ns_created:
            with open(nsf) as ns:
                obj = yaml.safe_load(ns)
                assert obj == {
                    "apiVersion": "v1",
                    "kind": "Namespace",
                    "metadata": {
                        "annotations": {},
                        "labels": {"name": expected_ns},
                        "name": expected_ns,
                    },
                }

    if enabled is not None and not enabled:
        captured = capsys.readouterr()
        assert "Skipping disabled filter" in captured.out


@pytest.mark.parametrize("escaping_path", ["../foo", "foo/../../bar", "/tmp/XXX"])
def test_postprocess_components_skips_escaping_output_path(
    tmp_path, cli_runner, capsys, escaping_path
):
    call_component_new(tmp_path, cli_runner)

    component_dir = tmp_path / "dependencies" / "test-component"

    # NOTE(sg): We generate a unique tempdir here when testing whether an absolute output path can
    # escape the component instance's output directory.
    tdir = tempfile.TemporaryDirectory()
    if escaping_path == "/tmp/XXX":
        escaping_path = Path(tdir.name) / "foo"

    f = _make_ns_filter(tmp_path, "myns", jsonnet=True, create_namespace=True)
    filterpath = component_dir / f["filters"][0]["filter"]
    with open(filterpath, "w") as ff:
        ff.write(dedent(f"""
                {"{"}
                    '{escaping_path}': {"{"}escaped: true{"}"},
                    'foo': {"{"}escaped: false{"}"},
                {"}"}
                """))

    testf, config, inventory, components = _setup(tmp_path, f)

    postprocess_components(config, inventory, components)

    out_dir = tmp_path / "compiled" / "test-component"
    fpath = out_dir / f["filters"][0]["path"]
    escaped_path = (fpath / f"{escaping_path}.yaml").resolve()
    regular_path = (fpath / "foo.yaml").resolve()
    captured = capsys.readouterr()

    assert not escaped_path.exists()
    assert (
        f"   > {escaped_path} isn't a subdirectory of {fpath}, skipping..."
        in captured.out
    )
    assert regular_path.exists()
    with open(regular_path, "r") as of:
        ofcontents = yaml.safe_load(of)
        assert ofcontents == {"escaped": False}

    tdir.cleanup()


@pytest.mark.parametrize(
    "error,expected",
    [
        (
            "enabled-not-bool",
            "Filter key 'enabled' is not a boolean",
        ),
        (
            "missing-key-type",
            "\"Filter is missing required key(s) {'type'}\"",
        ),
        (
            "missing-key-filter",
            "\"Filter is missing required key(s) {'filter'}\"",
        ),
        (
            "unknown-type",
            "Filter has unknown type jinja2",
        ),
        (
            "no-filter",
            "Jsonnet filter definition does not exist",
        ),
        (
            "invalid-path",
            "Builtin filter called on path {} which isn't a subdirectory of the component instance output directory {}",
        ),
        (
            "absolute-invalid-path",
            "Builtin filter called on path {} which isn't a subdirectory of the component instance output directory {}",
        ),
    ],
)
def test_postprocess_invalid_jsonnet_filter(
    capsys, tmp_path, cli_runner, error: str, expected: str
):
    call_component_new(tmp_path, cli_runner)

    f = _make_jsonnet_filter(tmp_path, "override")
    filtername = f["filters"][0]["filter"]
    if error == "enabled-not-bool":
        f["filters"][0]["enabled"] = "true"
    elif error == "missing-key-type":
        del f["filters"][0]["type"]
    elif error == "missing-key-filter":
        del f["filters"][0]["filter"]
        filtername = "<unknown>"
    elif error == "unknown-type":
        f["filters"][0]["type"] = "jinja2"
    elif error == "no-filter":
        f["filters"][0]["filter"] = "invalid.jsonnet"
        filtername = "invalid.jsonnet"
    elif error == "invalid-path":
        f["filters"][0]["path"] = "../test"
        out_dir = tmp_path / "compiled" / "test-component"
        fpath = (out_dir / "../test").resolve()
        expected = expected.format(fpath, out_dir)
    elif error == "absolute-invalid-path":
        f["filters"][0]["path"] = "/tmp/test"
        out_dir = tmp_path / "compiled" / "test-component"
        fpath = "/tmp/test"
        expected = expected.format(fpath, out_dir)
    else:
        raise NotImplementedError(f"Unknown test case {error}")

    testf, config, inventory, components = _setup(tmp_path, f)

    postprocess_components(config, inventory, components)

    assert testf.exists()
    captured = capsys.readouterr()
    msg = f"Skipping filter '{filtername}' with invalid definition {f['filters'][0]}: {expected}"
    assert msg in captured.out


@pytest.mark.parametrize(
    "filtername,error,expected",
    [
        (
            "helm_namespace",
            "no-namespace",
            "Builtin filter 'helm_namespace': filter argument 'namespace' is required",
        ),
        (
            "helm_namespace",
            "no-filterargs",
            "\"Builtin filter is missing required key 'filterargs'\"",
        ),
        (
            "helm_namespace",
            "invalid-output-path",
            "Builtin filter called on path which doesn't exist",
        ),
        (
            "helm_namespace",
            "output-path-escape",
            "Builtin filter called on path {} which isn't a subdirectory of the component instance output directory {}",
        ),
        (
            "foo_filter",
            "no-filter",
            "Unknown builtin filter: foo_filter",
        ),
    ],
)
def test_postprocess_invalid_builtin_filter(
    capsys, tmp_path, cli_runner, filtername: str, error: str, expected: str
):
    call_component_new(tmp_path, cli_runner)

    f = _make_builtin_filter("myns")
    f["filters"][0]["filter"] = filtername

    raises = True

    if error == "no-namespace":
        del f["filters"][0]["filterargs"]["namespace"]
    elif error == "no-filterargs":
        del f["filters"][0]["filterargs"]
        raises = False
    elif error == "invalid-output-path":
        f["filters"][0]["path"] = "does-not-exist"
        raises = False
    elif error == "no-filter":
        raises = False
    elif error == "output-path-escape":
        f["filters"][0]["path"] = "../test"
        out_dir = tmp_path / "compiled" / "test-component"
        fpath = (out_dir / "../test").resolve()
        expected = expected.format(fpath, out_dir)
        raises = False
    else:
        raise NotImplementedError(f"Unknown test case {error}")

    testf, config, inventory, components = _setup(tmp_path, f)

    if raises:
        with pytest.raises(click.ClickException) as e:
            postprocess_components(config, inventory, components)

        assert expected in str(e.value)

    else:
        postprocess_components(config, inventory, components)

        captured = capsys.readouterr()
        msg = f"Skipping filter '{filtername}' with invalid definition {f['filters'][0]}: {expected}"
        assert msg in captured.out


def test_postprocess_run_builtin_filter_raises_exception(tmp_path):
    config = Config(work_dir=tmp_path)
    with pytest.raises(builtin_filters.UnknownBuiltinFilter):
        builtin_filters.run_builtin_filter(
            config, {}, {}, "my-component", "foo_filter", tmp_path
        )


@pytest.mark.parametrize("basename", [True, False])
def test_postprocess_jsonnet_list_dir(tmp_path, basename):
    files = ["1.txt", "2.txt", "3.txt"]
    for f in files:
        (tmp_path / f).touch()

    result = jsonnet_pp._list_dir(tmp_path, basename=basename)

    if basename:
        expected = files
    else:
        expected = sorted(tmp_path / f for f in files)

    assert sorted(result) == sorted(expected)


@pytest.mark.parametrize("full_rel", [True, False])
def test_postprocess_jsonnet_try_path(tmp_path, full_rel):
    rel = "test.txt"
    testf = tmp_path / rel
    if full_rel:
        rel = str((tmp_path / "test.txt").absolute())

    with open(testf, "w") as fh:
        fh.write("Test")

    path, contents = jsonnet_pp._try_path(tmp_path, rel)

    assert path == str(testf)
    assert contents == b"Test"


@pytest.mark.parametrize(
    "rel,expected",
    [
        ("./", "Attempted to import a directory"),
        ("", "Got invalid filename (empty string)."),
    ],
)
def test_postprocess_jsonnet_try_path_dir(tmp_path, rel, expected):
    with pytest.raises(RuntimeError) as e:
        jsonnet_pp._try_path(tmp_path, rel)

    assert expected in str(e.value)


@pytest.mark.parametrize("basedir", ["src", "."])
@pytest.mark.parametrize("floc", ["vendor", "."])
def test_postprocess_jsonnet_import_cb(tmp_path, basedir, floc):
    testf = tmp_path / floc / "test.txt"
    testf.parent.mkdir(exist_ok=True, parents=True)
    with open(testf, "w") as fh:
        fh.write(f"Test {testf.parent}")

    # Relative basedir doesn't pick up file in basedir/rel, so we pass the absolute
    # basedir.
    bdir = str((tmp_path / basedir).absolute())
    path, contents = jsonnet_pp._import_cb(tmp_path, bdir, "test.txt")

    assert path == str(testf)
    assert contents == f"Test {tmp_path / floc}".encode("utf-8")


def test_postprocess_jsonnet_import_cb_notfound(tmp_path):
    with pytest.raises(RuntimeError) as e:
        jsonnet_pp._import_cb(tmp_path, ".", "test.txt")

    assert "File not found" in str(e.value)

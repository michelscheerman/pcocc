import pytest

from pcocc.config.templates import TEMPLATE_SETTINGS, DriveImageType
from pcocc.errors import InvalidConfigurationError


def load_tpls(context, datadir, tpl_file):
    context.rsets.load(str(datadir / 'resources.yaml'))
    context.tpls.load(str(datadir / tpl_file), 'user')
    return context.tpls


def test_template_inheritance(datadir, context):
    tpls = load_tpls(context, datadir, 'templates_herit.yaml')

    # Check that we have all templates and resource placeholders
    assert len(tpls) == 5

    # Test non-existing template
    with pytest.raises(KeyError):
        _ = tpls['not_found']

    # Test inheritance and overloading
    for attr, params in TEMPLATE_SETTINGS.items():
        if attr in ('placeholder', 'inherits'):
            continue

        assert (getattr(tpls['example'], attr) !=
                getattr(tpls['overloads'], attr))

        if params[2]:
            # Heritable: same value as the parent
            assert (getattr(tpls['example'], attr) ==
                    getattr(tpls['herits'], attr))
        else:
            # Non-heritable: default value
            assert getattr(tpls['herits'], attr) == params[1]


@pytest.mark.parametrize('conf_file, expected_error', [
    ('templates_syntax.yaml', 'line 5'),
    ('templates_missing.yaml', 'No such file'),
    ('templates_bad_herit.yaml', 'inherits from invalid template'),
    ('templates_bad_rset.yaml', 'invalid resource set'),
    ('templates_bad_name.yaml', 'restricted'),
])
def test_bad_templates(conf_file, expected_error, datadir, context):
    context.rsets.load(str(datadir / 'resources.yaml'))

    with pytest.raises(InvalidConfigurationError) as err:
        context.tpls.load(str(datadir / conf_file), 'user', required=True)
    assert expected_error in str(err.value)


EXAMPLE_ROWS = {
    'disk-cache': 'writeback',
    'user-data': 'example',
    'nic-model': 'e1000',
    'image': 'example',
    'description': 'example',
    'full-node': 'True',
    'emulator-cores': '2',
    'resource-set': 'default',
    'remote-display': 'spice',
    'instance-id': 'example',
    'mount-points': "{'homedir': {'path': '/home'}}",
    'qemu-bin': '/path/to/qemu/bin/qemu-system-x86',
    'custom-args': "['-cdrom', '/path/to/my-iso']",
    'machine-type': 'q35',
    'image-revision': 'N/A',
}


def test_template_describe_explicit(datadir, context):
    tpls = load_tpls(context, datadir, 'templates_herit.yaml')

    rows = {setting: (inherited, value)
            for setting, inherited, value in tpls['example'].describe()}

    assert set(rows) == set(EXAMPLE_ROWS)
    for setting, value in EXAMPLE_ROWS.items():
        inherited, actual = rows[setting]
        assert actual == value
        assert inherited is False


def test_template_describe_inherited(datadir, context):
    tpls = load_tpls(context, datadir, 'templates_herit.yaml')

    rows = {setting: (inherited, value)
            for setting, inherited, value in tpls['herits'].describe()}

    # Same settings visible as the parent, plus the inherits link, minus
    # the non-heritable description
    expected = (set(EXAMPLE_ROWS) - {'description'}) | {'inherits'}
    assert set(rows) == expected

    for setting, (inherited, value) in rows.items():
        if setting in ('inherits', 'image-revision'):
            assert inherited is False
        else:
            assert inherited is True
            assert value == EXAMPLE_ROWS[setting]


def test_placeholder_describe_restricted(datadir, context):
    tpls = load_tpls(context, datadir, 'templates_herit.yaml')

    with pytest.raises(InvalidConfigurationError, match='restricted'):
        tpls[tpls.resource_template('default')].describe()


@pytest.mark.parametrize('image_path, resolved_image, revision', [
    ('image_simple', 'image_simple/image', 0),
    ('image_rev', 'image_rev/image-rev3', 3),
    ('image_bad', None, 0),
    ('image', None, 0),
])
def test_template_resolve_image(image_path, resolved_image, revision,
                                monkeypatch, datadir, context):
    monkeypatch.setenv('EXAMPLE_IMAGE_PATH', str(datadir / image_path))

    tpls = load_tpls(context, datadir, 'templates_images.yaml')

    assert tpls['example'].image_type() == DriveImageType.DIR

    if resolved_image:
        image, rev = tpls['example'].resolve_image()
        assert image.endswith(resolved_image)
        assert rev == revision
    else:
        with pytest.raises(InvalidConfigurationError):
            tpls['example'].resolve_image()

import pytest

from pcocc.config.models import EthernetSettings
from pcocc.config.networks import VNetworkConfig
from pcocc.errors import InvalidConfigurationError


@pytest.mark.parametrize('conf_file, expected_error', [
    ('networks_syntax.yaml', 'line 8'),
    ('networks_unknown.yaml', "'xxx' is not one of"),
    ('networks_toplevel.yaml', 'line 6'),
    ('networks_addparam.yaml', "'foo' was unexpected"),
    ('networks_badname.yaml', '000badname'),
])
def test_bad_network_config(conf_file, expected_error, datadir):
    vnets = VNetworkConfig()
    with pytest.raises(InvalidConfigurationError) as err:
        vnets.load(str(datadir / conf_file))
    assert expected_error in str(err.value)


def test_missing_network_config(datadir):
    vnets = VNetworkConfig()
    with pytest.raises(InvalidConfigurationError) as err:
        vnets.load('')
    assert 'No such file or directory' in str(err.value)


def test_good_network_config(datadir):
    vnets = VNetworkConfig()
    vnets.load(str(datadir / 'networks_all.yaml'))
    assert len(vnets) == 6

    # Typed settings are exposed with defaults applied
    nat = vnets['nat-rssh']
    assert nat.type == 'ethernet'
    assert isinstance(nat.settings, EthernetSettings)
    assert nat.settings.network_layer == 'L3'
    assert nat.settings.int_network == '10.251.0.0/16'
    assert nat.settings.mac_prefix == '52:54:00'
    assert nat.settings.reverse_nat is not None
    assert nat.settings.reverse_nat.vm_port == 22
    assert nat.settings.host_if_suffix == '-ib'

    pv = vnets['pv']
    assert pv.settings.network_layer == 'L2'

    ib = vnets['ib']
    assert ib.type == 'infiniband'
    assert ib.settings.min_pkey == '0x2000'

    assert vnets['gpu'].settings.host_device_addrs == [
        '0000:00:04', '0000:00:06', '0000:00:07']
    assert vnets['hostib'].settings.host_device == 'mlx5_0'
    assert vnets['hosteth'].settings.host_bridge == 'br0'

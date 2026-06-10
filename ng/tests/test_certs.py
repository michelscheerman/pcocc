import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

from pcocc.agent.certs import CA_COMMON_NAME, Cert, UserCA
from pcocc.errors import PcoccError


@pytest.fixture(scope='module')
def ca():
    return UserCA.new()


def test_ca_is_self_signed_root(ca):
    cert = x509.load_pem_x509_certificate(ca.cert)

    assert cert.subject == cert.issuer
    cn = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    assert cn[0].value == CA_COMMON_NAME

    basic = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    assert basic.value.ca is True

    # Without an explicit ca cert, the CA is its own trust root
    assert ca.ca_cert == ca.cert


def test_host_cert_chains_to_ca(ca):
    host = ca.gen_cert('node1')

    cert = x509.load_pem_x509_certificate(host.cert)
    ca_cert = x509.load_pem_x509_certificate(ca.cert)

    cn = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    assert cn[0].value == 'node1'
    assert cert.issuer == ca_cert.subject
    assert host.ca_cert == ca.cert

    # Modern TLS stacks require a SAN for hostname verification
    san = cert.extensions.get_extension_for_class(
        x509.SubjectAlternativeName)
    assert san.value.get_values_for_type(x509.DNSName) == ['node1']

    basic = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    assert basic.value.ca is False

    # The signature verifies against the CA public key
    ca_cert.public_key().verify(cert.signature,
                                cert.tbs_certificate_bytes,
                                padding.PKCS1v15(),
                                cert.signature_hash_algorithm)

    # The private key matches the certificate
    key = serialization.load_pem_private_key(host.key, password=None)
    assert key.public_key().public_numbers() == \
        cert.public_key().public_numbers()


def test_yaml_roundtrip(ca):
    host = ca.gen_cert('node1')

    loaded = Cert.load_yaml(host.dump_yaml())
    assert loaded.key == host.key
    assert loaded.cert == host.cert
    assert loaded.ca_cert == ca.cert

    # The legacy serialization fields are preserved
    import yaml
    data = yaml.safe_load(host.dump_yaml())
    assert set(data) == {'key_data', 'cert_data', 'ca_cert_data'}


def test_load_invalid_yaml():
    with pytest.raises(PcoccError, match='Unable to load certificate'):
        Cert.load_yaml('not-a-cert')

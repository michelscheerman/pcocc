#  Copyright (C) 2014-2015 CEA/DAM/DIF
#
#  This file is part of PCOCC, a tool to easily create and deploy
#  virtual machines using the resource manager of a compute cluster.
#
#  PCOCC is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  PCOCC is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with PCOCC. If not, see <http://www.gnu.org/licenses/>
"""TLS certificates for the agent tree overlay network.

A per-user root CA signs one certificate per host; both ends of every
tree connection authenticate with them (mTLS). Built on the
``cryptography`` package (the legacy implementation used the deprecated
pyOpenSSL); the YAML serialization stored in the key/value store stays
identical so legacy-written credentials remain loadable.
"""
import datetime
import logging
from typing import Optional

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from ..errors import PcoccError

KEY_SIZE = 2048
VALIDITY_DAYS = 9999
CA_COMMON_NAME = 'PcoccUserCA'


def _generate_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537,
                                    key_size=KEY_SIZE)


def _key_pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption())


def _build_cert(subject_cn: str, public_key: 'rsa.RSAPublicKey',
                issuer_cn: str, issuer_key: rsa.RSAPrivateKey,
                serial: int, days: int, is_ca: bool) -> x509.Certificate:
    subject = x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, subject_cn)])
    issuer = x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, issuer_cn)])

    now = datetime.datetime.utcnow()
    builder = (x509.CertificateBuilder()
               .subject_name(subject)
               .issuer_name(issuer)
               .public_key(public_key)
               .serial_number(serial)
               .not_valid_before(now)
               .not_valid_after(now + datetime.timedelta(days=days))
               .add_extension(x509.BasicConstraints(ca=is_ca,
                                                    path_length=None),
                              critical=True))
    if not is_ca:
        # Unlike the legacy certs, include a SAN: modern TLS stacks no
        # longer fall back to the CN for hostname verification
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(subject_cn)]),
            critical=False)

    return builder.sign(issuer_key, hashes.SHA256())


class Cert:
    """A key/certificate pair with the CA certificate that signed it."""

    def __init__(self, key_data: bytes, cert_data: bytes,
                 ca_cert_data: Optional[bytes] = None):
        self.key = key_data
        self.cert = cert_data
        self._ca_cert_data = ca_cert_data

    @property
    def ca_cert(self) -> bytes:
        if self._ca_cert_data:
            return self._ca_cert_data
        return self.cert

    def dump_yaml(self) -> str:
        """Serializes in the legacy on-store format."""
        return yaml.dump({
            'key_data': self.key.decode(),
            'cert_data': self.cert.decode(),
            'ca_cert_data': (self._ca_cert_data.decode()
                             if self._ca_cert_data else None)})

    @classmethod
    def load_yaml(cls, yaml_data: str) -> 'Cert':
        try:
            data = yaml.safe_load(yaml_data)
            key_data = data['key_data']
            cert_data = data['cert_data']
            ca_cert_data = data['ca_cert_data']
        except (KeyError, TypeError, yaml.YAMLError) as err:
            raise PcoccError(
                'Unable to load certificate: ' + str(err)) from None

        return cls(key_data.encode(), cert_data.encode(),
                   ca_cert_data.encode() if ca_cert_data else None)


class UserCA(Cert):
    """Root certificate signing the per-host agent certificates of a
    user."""

    @classmethod
    def new(cls, days: int = VALIDITY_DAYS) -> 'UserCA':
        logging.debug('Generating CA cert...')
        key = _generate_key()
        cert = _build_cert(CA_COMMON_NAME, key.public_key(),
                           CA_COMMON_NAME, key, serial=1, days=days,
                           is_ca=True)
        return cls(_key_pem(key),
                   cert.public_bytes(serialization.Encoding.PEM))

    def gen_cert(self, cn: str, days: int = VALIDITY_DAYS) -> Cert:
        """Issues a host certificate signed by this CA."""
        logging.debug('Generating cert for %s', cn)
        ca_key = serialization.load_pem_private_key(self.key,
                                                    password=None)
        assert isinstance(ca_key, rsa.RSAPrivateKey)

        key = _generate_key()
        cert = _build_cert(cn, key.public_key(), CA_COMMON_NAME, ca_key,
                           serial=x509.random_serial_number(), days=days,
                           is_ca=False)
        return Cert(_key_pem(key),
                    cert.public_bytes(serialization.Encoding.PEM),
                    self.cert)

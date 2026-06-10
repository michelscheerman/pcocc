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
"""IP and MAC address computation helpers (pure functions)."""
import socket
import struct


def make_mask(num_bits: int) -> int:
    """Returns a netmask of num_bits as an integer."""
    return ((2 << num_bits - 1) - 1) << (32 - num_bits)


def dotted_quad_to_num(ip: str) -> int:
    """Converts a decimal dotted quad string to an integer."""
    return struct.unpack('!L', socket.inet_aton(ip))[0]


def num_to_dotted_quad(addr: int) -> str:
    """Converts an integer to a dotted quad string."""
    return socket.inet_ntoa(struct.pack('!L', addr))


def get_ip_on_network(netaddr: str, offset: int) -> str:
    return num_to_dotted_quad(dotted_quad_to_num(netaddr) + offset)


def mac_prefix_digits(prefix: str) -> int:
    return len(prefix.replace(':', ''))


def mac_suffix_len(prefix: str) -> int:
    return 12 - mac_prefix_digits(prefix)


def mac_suffix_count(prefix: str) -> int:
    return 16 ** mac_suffix_len(prefix)


def mac_gen_hwaddr(prefix: str, num: int) -> str:
    """Generates the num-th MAC address with the given prefix.

    Negative ids count down from the end of the suffix space (used for
    infrastructure addresses such as gateways).
    """
    max_id = mac_suffix_count(prefix)
    if num < 0:
        num = max_id + num
    if num < 0 or num >= max_id:
        raise ValueError('Invalid id for this MAC prefix')

    suffix = f'{num:x}'.zfill(mac_suffix_len(prefix))
    suffix = ':'.join(suffix[i:i + 2] for i in range(0, len(suffix), 2))
    return prefix + ':' + suffix


def resolve_host(host: str) -> str:
    data = socket.gethostbyname_ex(host)
    return data[2][0]

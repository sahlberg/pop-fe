#!/usr/bin/env python
# coding: utf-8
#
# Decrypt the PGD containers and unscramble the ATRAC3 audio tracks found in
# PSN releases of PS1 games (PS Classics).
#
# The key of a PGD container is not secret: it can be calculated from the MAC
# that is stored in the container, so nothing but the EBOOT.PBP is needed.
#
# Based on the documentation of the formats in kirk_engine (tpu) and
# psxtract (Hykem).

import struct

try:
    # Either pycryptodome or the old pycrypto
    from Crypto.Cipher import AES
except ImportError:
    AES = None

PGD_MAGIC = b'\x00PGD'
PGD_HEADER_SIZE = 0x90

# Keys from the KIRK engine, by key slot
_KIRK_38 = bytes.fromhex('12468d7e1c42209bba5426835eb03303')
_KIRK_39 = bytes.fromhex('c43bb6d653ee67493ea95fbc0ced6f8a')
_KIRK_63 = bytes.fromhex('9c9b1372f8c640cf1c62f5d592ddb582')
# Constants from amctrl.prx
_AMCTRL_MAC = bytes.fromhex('e350ed1d910a1fd029bb1c3ef34077fb')
_AMCTRL_CIPHER_1 = bytes.fromhex('135fa47cab395ba476b8cca98f3a0445')
_AMCTRL_CIPHER_2 = bytes.fromhex('678d7fa32a9ca0d1508ad8385e4b017e')
# The fixed key for the MAC of the PGD header
_DNAS_KEY = bytes.fromhex('ede25d2dbbf812e53c5c5932fae3e243')


class PGDError(Exception):
    pass


def _xor(a, b):
    n = len(a)
    return (int.from_bytes(a, 'big') ^ int.from_bytes(b, 'big')).to_bytes(n, 'big')


def _ecb(key):
    return AES.new(key, AES.MODE_ECB)


def _cbc(key):
    return AES.new(key, AES.MODE_CBC, bytes(16))


def _cmac(key, data):
    """AES-CMAC. pycrypto does not have it. All data that is checked here is
    a multiple of 16 bytes so there is no need to handle padding."""
    k = int.from_bytes(_ecb(key).encrypt(bytes(16)), 'big') << 1
    if k >> 128:
        k = (k & ((1 << 128) - 1)) ^ 0x87
    last = _xor(data[-16:], k.to_bytes(16, 'big'))
    return _cbc(key).encrypt(data[:-16] + last)[-16:]


def _bbmac(data):
    """sceDrmBBMac, up to where the version key gets mixed in"""
    return _xor(_cmac(_KIRK_38, data), _AMCTRL_MAC)


def _stored_mac(mac, mac_type):
    return _ecb(_KIRK_63).decrypt(mac) if mac_type == 3 else mac


def _check_mac(data, mac, mac_type, key):
    return _ecb(_KIRK_38).encrypt(_xor(_bbmac(data), key)) == \
        _stored_mac(mac, mac_type)


def _bbcipher(data, header_key, version_key):
    """sceDrmBBCipher. data must be a multiple of 16 bytes"""
    k = _xor(_xor(header_key, version_key), _AMCTRL_CIPHER_2)
    k = _xor(_ecb(_KIRK_39).decrypt(k), _AMCTRL_CIPHER_1)
    ctr = b''.join([k[:12] + struct.pack('<I', i + 1)
                    for i in range(len(data) // 16)])
    return _xor(data, _cbc(_KIRK_63).decrypt(ctr))


def is_pgd(buf):
    return buf[:4] == PGD_MAGIC


def decrypt_pgd(buf):
    """Decrypt the PGD container at the start of buf and return its content.
    buf may be longer than the container. Raises PGDError if it can not be
    decrypted or if any of the checksums are wrong."""
    if AES is None:
        raise PGDError('Decrypting needs pycryptodome. Install it with: '
                       'pip3 install pycryptodome')
    buf = bytes(buf)
    if not is_pgd(buf) or len(buf) < PGD_HEADER_SIZE:
        raise PGDError('Not a PGD container')
    key_index, drm_type = struct.unpack_from('<II', buf, 4)
    if drm_type != 1:
        raise PGDError('The PGD container is locked to one specific console')
    mac_type = 3 if key_index > 1 else 1

    if not _check_mac(buf[:0x80], buf[0x80:0x90], mac_type, _DNAS_KEY):
        raise PGDError('Wrong checksum for the PGD header')

    version_key = _xor(_bbmac(buf[:0x70]),
                       _ecb(_KIRK_38).decrypt(_stored_mac(buf[0x70:0x80], mac_type)))

    desc = _bbcipher(buf[0x30:0x60], buf[0x10:0x20], version_key)
    data_size, block_size, data_offset = struct.unpack_from('<III', desc, 0x14)
    size = (data_size + 15) & ~15
    table = data_offset + size
    if not data_size or not block_size or block_size % 16 or \
            data_offset < PGD_HEADER_SIZE:
        raise PGDError('Invalid PGD header')
    blocks = (size + block_size - 1) // block_size
    if table + blocks * 16 > len(buf):
        raise PGDError('The PGD container is truncated')
    if not _check_mac(buf[table:table + blocks * 16], buf[0x60:0x70],
                      mac_type, version_key):
        raise PGDError('Wrong checksum for the PGD block table')
    for i in range(blocks):
        o = data_offset + i * block_size
        if not _check_mac(buf[o:min(o + block_size, table)],
                          buf[table + i * 16:table + i * 16 + 16],
                          mac_type, version_key):
            raise PGDError('Wrong checksum for PGD block %d' % i)

    # The first 16 bytes of the decrypted descriptor are the key for the data
    return _bbcipher(buf[data_offset:table], desc[:16], version_key)[:data_size]


def unscramble_atrac3(data, key):
    """Unscramble an audio track. key is from the audio track table."""
    out = bytearray(data)
    for o in range(0, len(data) - 0x17f, 0x180):
        w = struct.unpack_from('<96I', data, o)
        struct.pack_into('<96I', out, o, w[0] ^ key,
                         *[v ^ ((key + p * 123456789) & 0xffffffff)
                           for p, v in zip(w, w[1:])])
        key = (key >> 1) | ((key & 1) << 31)
    return bytes(out)

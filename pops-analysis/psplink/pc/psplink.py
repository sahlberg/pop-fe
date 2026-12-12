"""Talk to psplink on a PSP, the way pspsh does, from Python.

usbhostfs_pc serves psplink's shell on TCP 127.0.0.1:10000.  A command goes
out as its arguments, each NUL-terminated, then a 0x01 byte.  Replies come back in frames:
0xFF <payload> 0xFE.  A payload starting with 0xFD (success) or 0xFC (error)
ends the command; 0xFB is the new cwd, 0xF8 a disassembly request
("0xADDR:0xWORD"), anything else is output text.

Memory goes through files: psplink's savemem/loadmem write and read
host0:/..., which usbhostfs_pc maps to a directory on this PC (hostdir).
That keeps the PSP side generic: it only moves bytes.
"""
import os
import re
import socket
import time

BEGIN, END, SUCCESS, ERROR, CWD, DISASM = 0xFF, 0xFE, 0xFD, 0xFC, 0xFB, 0xF8


class PspLinkError(Exception):
    pass


class Result:
    def __init__(self, ok, text, disasm):
        self.ok = ok
        self.text = text            # output text, as psplink printed it
        self.disasm = disasm        # [(addr, word)] from 0xF8 frames

    @property
    def lines(self):
        return self.text.splitlines()

    def __str__(self):
        return self.text


class PspLink:
    def __init__(self, hostdir, host='127.0.0.1', port=10000, timeout=30.0):
        """hostdir: the directory usbhostfs_pc serves as host0:."""
        self.hostdir = hostdir
        self.timeout = timeout
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.buf = b''

    def close(self):
        if getattr(self, '_bounce_uid', None) is not None:
            try:
                self.cmd('mfree', '0x%08x' % self._bounce_uid)
            except (PspLinkError, OSError):
                pass
            self._bounce_uid = self._bounce_addr = None
        self.sock.close()

    def _frames(self, deadline):
        while True:
            i = self.buf.find(bytes([BEGIN]))
            if i >= 0:
                j = self.buf.find(bytes([END]), i)
                if j >= 0:
                    payload = self.buf[i + 1:j]
                    self.buf = self.buf[j + 1:]
                    yield payload
                    continue
            if time.time() > deadline:
                raise PspLinkError('timeout waiting for psplink')
            self.sock.settimeout(max(0.1, deadline - time.time()))
            try:
                d = self.sock.recv(65536)
            except socket.timeout:
                continue
            if not d:
                raise PspLinkError('connection closed')
            self.buf += d

    def cmd(self, *args, timeout=None):
        """Run one psplink command; returns a Result."""
        out = b''.join(str(a).encode() + b'\0' for a in args) + b'\1'
        self.sock.sendall(out)
        deadline = time.time() + (timeout or self.timeout)
        text, dis = [], []
        for p in self._frames(deadline):
            if not p:
                continue
            t = p[0]
            if t in (SUCCESS, ERROR):
                return Result(t == SUCCESS, ''.join(text), dis)
            if t == CWD:
                continue
            if t == DISASM:
                a, w = p[1:].decode().split(':')
                dis.append((int(a, 16), int(w, 16)))
                continue
            text.append(p.decode('latin-1'))

    def check(self, *args, **kw):
        r = self.cmd(*args, **kw)
        if not r.ok:
            raise PspLinkError('%s failed: %s' % (' '.join(map(str, args)), r.text.strip()))
        return r

    # ---- memory, as bytes, through host0: files ----
    BOUNCE = 0x4000

    def _bounce(self):
        """A kernel-RAM buffer psplink allocated, for memory USB can't read."""
        if getattr(self, '_bounce_addr', None) is None:
            r = self.check('malloc', '1', 'popsdbg_bounce', 'l', str(self.BOUNCE))
            m = re.search(r'UID:0x([0-9A-Fa-f]+), Head:0x([0-9A-Fa-f]+)', r.text)
            if not m:
                raise PspLinkError('malloc: ' + r.text.strip())
            self._bounce_uid = int(m.group(1), 16)
            self._bounce_addr = int(m.group(2), 16)
        return self._bounce_addr

    def read(self, addr, size, name='.psplink_rd.bin'):
        # the scratchpad (cached or not): savemem's file write can't take it
        if (addr & 0xBFFFFFFF) in range(0x00010000, 0x00014000):
            out = b''
            while size:
                c = min(size, self.BOUNCE)
                self.check('copymem', '0x%08x' % addr, '0x%08x' % self._bounce(), str(c))
                out += self.read(self._bounce(), c, name)
                addr += c
                size -= c
            return out
        path = os.path.join(self.hostdir, name)
        if os.path.exists(path):
            os.remove(path)
        self.check('savemem', '0x%08x' % addr, str(size), 'host0:/' + name,
                   timeout=max(self.timeout, size / 1e6 + 10))
        with open(path, 'rb') as f:
            data = f.read()
        if len(data) != size:
            raise PspLinkError('read 0x%08x: got %d of %d bytes' % (addr, len(data), size))
        return data

    def write(self, addr, data, name='.psplink_wr.bin'):
        path = os.path.join(self.hostdir, name)
        with open(path, 'wb') as f:
            f.write(data)
        self.check('loadmem', '0x%08x' % addr, 'host0:/' + name)

    def read32(self, addr):
        return int.from_bytes(self.read(addr, 4), 'little')

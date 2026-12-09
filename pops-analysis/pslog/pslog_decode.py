#!/usr/bin/env python3
"""Decode host0:/ps1log.bin, the raw guest log ring records pslog.prx drains.

Each record is 4 little-endian words, written by the PS1 game
(tools/mkppf_pslog.py):

    w0 = tag << 24 | seq     tag 1 = CD DMA kick
    w1 = game frame counter
    w2 = a  (CD kick: destination address)
    w3 = b  (CD kick: 0x10000 | words)

The PSP side does no checking.  Here:
  * a jump in seq is an overrun: the ring wrapped before the plugin drained
    it, and that many records were lost;
  * a record whose seq is out of line while the NEXT record carries on the
    expected sequence is a torn slot: the guest overwrote it (with a newer
    record, seq + ring size) while USB was copying it out.

    python3 pslog_decode.py [host/ps1log.bin]
"""
import struct
import sys

TAGS = {1: 'cdkick', 2: 'irq', 3: 'cdctl', 4: 'loaddone', 0xFE: 'batch'}
CDL = {1: 'Getstat', 2: 'Setloc', 3: 'Play', 4: 'Forward', 5: 'Backward', 6: 'ReadN', 7: 'Standby', 8: 'Stop', 9: 'Pause', 10: 'Init', 11: 'Mute', 12: 'Demute', 13: 'Setfilter', 14: 'Setmode', 15: 'Getparam', 16: 'GetlocL', 17: 'GetlocP', 18: 'SetSession', 19: 'GetTN', 20: 'GetTD', 21: 'SeekL', 22: 'SeekP', 27: 'ReadS'}
MARKS = {   # SLUS-00330 v5 breadcrumb sites (tools/mkppf_mktpslog.py SITES)
    0x8009D6D8: 'loop:DrawSync', 0x8009D6E0: 'loop:VSync', 0x8009D6E8: 'loop:flip',
    0x8009D714: 'loop:bgfill', 0x8009D730: 'loop:DrawOTag', 0x8009D738: 'loop:next',
    0x800A945C: 'flip:PutDispEnv', 0x800A9464: 'flip:SetDispMask',
    0x800A9498: 'flip:drawenvA', 0x800A94A0: 'flip:drawenvB',
    0x800A9FD0: 'PutDrawEnv:build', 0x800AA008: 'PutDrawEnv:addque',
    0x800AA018: 'PutDrawEnv:memcpy', 0x800A9F60: 'DrawOTag:addque',
    0x800AB700: 'addque:kick', 0x800AB72C: 'addque:after',
}
MARKS.update({   # SLUS-00751 Eggs of Steel (tools/mkppf_eospslog.py)
    0x80047014: 'DecDCTin(buf,cnt)',
    0x800172F0: 'DCTout:CDcb', 0x8002FC30: 'DCTout:fc30', 0x800302BC: 'DCTout:start',
    0x80030388: 'DCTout:0388', 0x8003049C: 'DCTout:DMA1cb', 0x800306A4: 'DCTout:06a4',
    0x80030778: 'DCTout:0778',
})
CB_SYNC = {0x80049648, 0x800498C8, 0x80049D24, 0x8004A640}   # SLUS-00751 slot A jalr sites
IRQ_BITS = ['VBL', 'GPU', 'CD', 'DMA', 'T0', 'T1', 'T2', 'PAD', 'SIO', 'SPU', 'LGT']


def main(path):
    data = open(path, 'rb').read()
    n = len(data) // 16
    if len(data) % 16:
        print(f'warning: {len(data) % 16} trailing bytes ignored')
    expect = None
    lost = torn = 0
    recs = [struct.unpack_from('<4I', data, i * 16) for i in range(n)]
    t0 = None
    for i, (w0, frame, a, b) in enumerate(recs):
        tag, seq = w0 >> 24, w0 & 0xFFFFFF
        if tag == 0xFE:             # v5 batch stamp: PSP time, head, vcount
            t0 = frame if t0 is None else t0
            print(f'        @ {(frame - t0) / 1000:10.3f} ms  head={a} vcount={b}')
            continue
        note = ''
        if expect is not None and seq != expect:
            nxt = recs[i + 1][0] & 0xFFFFFF if i + 1 < n else None
            if nxt == expect + 1:
                torn += 1
                note = f'   <-- TORN (slot {expect} overwritten during copy)'
                expect += 1
                print(f'{seq:7d} frame={frame:6d} ...{note}')
                continue
            lost += seq - expect
            note = f'   <-- LOST {seq - expect}'
        expect = seq + 1
        name = TAGS.get(tag, f'tag{tag}')
        if tag == 5:
            # v5 breadcrumb: w1 = $ra = call site + 8, w2/w3 = $a0/$a1 at the call
            print(f'{seq:7d} MARK {MARKS.get(frame - 8, hex(frame)):20s} a0={a:08x} a1={b:08x}{note}')
            expect = seq + 1
            continue
        if tag in (6, 7):   # SLUS-00751 sampler: DMA1 / DMA0 MADR, BCR, CHCR
            ch = 'DMA1 out' if tag == 6 else 'DMA0 in '
            print(f'{seq:7d} {ch} MADR={frame:08x} BCR={a:08x} (blocks left {a >> 16}) '
                  f'CHCR={b:08x}{" BUSY" if b >> 24 & 1 else ""}{note}')
            continue
        if tag == 8:
            print(f'{seq:7d} MDEC1={frame:08x} dbl={a & 0xFF} slice={a >> 8 & 0xFF} '
                  f'busy={a >> 16} vsync={b}{note}')
            continue
        if tag in (11, 12):   # SLUS-00751 cdlog: CdControl call / libcd ISR callback call
            site = frame - 8
            if tag == 11:
                print(f'{seq:7d} CdControl {CDL.get(a & 0xFF, hex(a)):9s} param={b:08x}  from {site:08x}{note}')
            else:
                slot = 'A(sync)' if site in CB_SYNC else 'B(ready)'
                ints = {1: 'INT1 DataReady', 2: 'INT2 Complete', 3: 'INT3 Ack', 4: 'INT4 DataEnd', 5: 'INT5 Error'}
                print(f'{seq:7d}   callback {slot:8s} {ints.get(a, hex(a)):15s} result={b:08x} (stat {b & 0xFF:02x})  site {site:08x}{note}')
            continue
        if tag == 10:
            print(f'{seq:7d} FREEZE DPCR={frame:08x} DICR={a:08x} I_STAT={b >> 16:04x} I_MASK={b & 0xFFFF:04x}{note}')
            continue
        if tag == 9:
            print(f'{seq:7d} CDREQ status={frame} chanmask={a:#x} sectors={b}{note}')
            continue
        if tag == 4:
            print(f'{seq:7d} LOAD-DONE file={frame >> 24:3d} size={frame & 0xFFFFFF:8d} '
                  f'dest={a:08x} returns_to={b:08x}{note}')
            expect = seq + 1
            continue
        if tag == 3:
            com = frame & 0xFF
            pb = a.to_bytes(4, 'little').hex(':')
            print(f'{seq:7d} CDCTL {CDL.get(com, hex(com)):9s} (com={com:2d}) param={pb} caller_ra={b:08x}{note}')
            expect = seq + 1
            continue
        if tag == 2:
            cause, istat = frame >> 16, frame & 0xFFFF
            src = '+'.join(n for k, n in enumerate(IRQ_BITS) if istat >> k & 1) or '-'
            print(f'{seq:7d} irq  istat={istat:04x} {src:14s} cause={cause:04x} '
                  f'epc={a:08x} ra={b:08x}{note}')
            expect = seq + 1
            continue
        if tag == 1:
            body = f'dest={a:08x} words={b & 0xFFFF:5d} ({(b & 0xFFFF) * 4} bytes)'
        else:
            body = f'a={a:08x} b={b:08x}'
        print(f'{seq:7d} frame={frame:6d} {name:7s} {body}{note}')
    print(f'\n{n} records, {lost} lost to overruns, {torn} torn')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'host/ps1log.bin')

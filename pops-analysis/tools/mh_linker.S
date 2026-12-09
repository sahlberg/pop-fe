# Monkey Hero (SLUS-00765) PSP fix: replacement for the prebuilt-GPU-stream linker
# at 0x8005eac0, placed in the dead FntPrint body (0x8001d38c + 8).
#
# The game's stream assets come pre-cut into DMA linked-list packets, stored in
# memory in REVERSE draw order (P1..Pn, drawn Pn..P1).  The original linker
# just chains them.  POPS mis-reads a 3-word GP0 header (A0 upload, 02 fill)
# that is split across a packet boundary: it takes the parameter words from
# the memory following the packet instead of the linked packet.
#
# This version also repairs every such split.  When packet p (drawn just before
# q, the packet below it in memory) ends with 0xA0000000 or 0x02000000 (k=1),
# or has it as its second-to-last word (k=2):
#   - take a 16-byte bridge B from the primitive pool: [len 3 | Q'] + the 3 words
#   - p.len -= k and p links to B
#   - Q' = q + 4*need (need = 3-k): a new header over the last moved word,
#     len LQ-need, keeping q's link
# The GPU still receives the identical word sequence; only packet boundaries
# move, so a false match on pixel data is harmless.
#
# in: a0 = OT index, a1 = buffer, a2 = byte size.  Clobbers only caller-saved regs.
# Assemble with --defsym OT_OFF=<gp offset of the OT base pointer>
#               --defsym POOL_OFF=<gp offset of the primitive pool pointer>
# (USA SLUS-00765: -0x7d54 / -0x7d50; mkppf_mh_linkfix.py reads them from each
# release's original linker).
        .set noreorder
        .set noat
        .text
        .globl mh_linker
mh_linker:
        srl   $v1, $a2, 2
        sll   $v1, $v1, 2
        addu  $a3, $a1, $v1          # end
        addu  $v0, $a1, $zero        # p
        addu  $t8, $a1, $zero        # first packet (no predecessor in the stream)
        sll   $a1, $a0, 2
        lw    $v1, OT_OFF($gp)      # OT base
        addu  $a0, $a1, $zero        # a0 = OT byte offset
        addu  $v1, $v1, $a1
        lw    $t0, 0($v1)            # current OT word = link for P1
        lui   $t7, 0x00ff
        ori   $t7, $t7, 0xffff       # 24-bit link mask
        lui   $v1, 0xff00
        b     test
        and   $v1, $t0, $v1          # OT word's top byte

loop:
        lw    $a2, 0($v0)
        lui   $a1, 0xff00
        and   $a2, $a2, $a1          # len << 24
        and   $a1, $t0, $t7
        or    $a1, $a2, $a1
        sw    $a1, 0($v0)            # p links to the previous packet (as the original)
        srl   $a2, $a2, 24           # L
        sll   $t1, $a2, 2            # 4L, kept for the advance
        beq   $v0, $t8, next         # first packet: nothing drawn after it in this stream
        addu  $t2, $v0, $t1          # &p[L]
        beq   $a2, $zero, next       # empty packet
        lui   $t5, 0xa000
        lw    $t3, 0($t2)            # last word
        lw    $t4, -4($t2)           # second-to-last (header if L==1; never matches)
        lui   $t6, 0x0200
        beq   $t3, $t5, k1
        nop
        beq   $t3, $t6, k1
        sltiu $at, $a2, 2            # (delay, harmless) L < 2 ?
        bne   $at, $zero, next       # k=2 needs two words in p
        nop
        beq   $t4, $t5, k2
        nop
        bne   $t4, $t6, next
        nop
k2:
        lw    $t3, -4($t2)           # header words, draw order
        lw    $t4, 0($t2)
        lw    $t5, 4($t0)
        b     fix
        addiu $t9, $zero, 2
k1:
        lw    $t3, 0($t2)
        lw    $t4, 4($t0)
        lw    $t5, 8($t0)
        addiu $t9, $zero, 1
fix:
        lw    $t6, 0($t0)            # q header
        addiu $at, $zero, 3
        subu  $at, $at, $t9          # need = 3 - k
        srl   $t2, $t6, 24           # LQ
        sltu  $t2, $t2, $at
        bne   $t2, $zero, next       # q too short: leave it alone
        nop
        lw    $t2, POOL_OFF($gp)      # B = pool pointer
        nop
        addiu $a1, $t2, 16
        sw    $a1, POOL_OFF($gp)
        sw    $t3, 4($t2)
        sw    $t4, 8($t2)
        sw    $t5, 12($t2)
        sll   $t3, $at, 2
        addu  $t3, $t0, $t3          # Q' = q + 4*need
        srl   $t4, $t6, 24
        subu  $t4, $t4, $at          # LQ - need
        sll   $t4, $t4, 24
        and   $t6, $t6, $t7          # q's link
        or    $t4, $t4, $t6
        sw    $t4, 0($t3)            # Q' header
        and   $t3, $t3, $t7
        lui   $t4, 0x0300
        or    $t4, $t4, $t3
        sw    $t4, 0($t2)            # B: len 3 -> Q'
        subu  $a2, $a2, $t9          # L - k
        sll   $a2, $a2, 24
        and   $t2, $t2, $t7
        or    $a2, $a2, $t2
        sw    $a2, 0($v0)            # p: len L-k -> B
next:
        addu  $t0, $v0, $zero
        addiu $t1, $t1, 4
        addu  $v0, $v0, $t1          # p += (L+1)*4 (original L)
test:
        bne   $v0, $a3, loop
        nop

        # unchanged tail of the original linker: 01000000 flush packet into the OT slot
        lw    $v0, POOL_OFF($gp)
        lui   $a1, 0xff
        addi  $v0, $v0, 8
        sw    $v0, POOL_OFF($gp)
        lw    $v0, POOL_OFF($gp)
        ori   $a3, $a1, 0xffff
        and   $a1, $t0, $a3
        lui   $a2, 0x100
        addiu $v0, $v0, -8
        or    $a1, $a1, $a2
        sw    $a1, 0($v0)
        and   $a1, $v0, $a3
        sw    $a2, 4($v0)
        lw    $v0, OT_OFF($gp)
        or    $v1, $v1, $a1
        addu  $v0, $v0, $a0
        jr    $ra
        sw    $v1, 0($v0)

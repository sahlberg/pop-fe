/*
 * ======================================================================
 *  BASE FEATURE - EVERY DATA.PSP POP-FE SHIPS MUST KEEP THIS.
 *
 *  Without it, any EBOOT with a raw (stored) 0x9300-byte block hangs
 *  forever when POPS reaches that block (test B3, 2026-12-12).  LZRC
 *  EBOOTs always have raw blocks for incompressible data (FMV): they are
 *  the Sony format that the PS3 requires (ps1_netemu rejects any block
 *  over 0x9300).  Deflate EBOOTs can have them too.
 *
 *  Any change to the launcher (savestates, debugger, menu patches, a new
 *  POPS build) must keep:
 *    1. raw_install() called after scePopsManLoadModule returns and
 *       before main.c does any I/O or lets POPS run (main.c holds
 *       priority 0x10 across the two);
 *    2. raw_read() calling the stub with length 0x9300;
 *    3. no other patch touching the site (on the PS Vita that is
 *       lzrcfix's site: raw_install() must run after lzrc_install()).
 *  Check: LAUNCH.TXT says raw_install=<site offset> (>= 0) and raw_mode=
 *  1 (PSP) or 2 (PS Vita), and README.md in this folder lists every base feature.  mkblob.py refuses a
 *  DATA.PSP without the RAWFIX tag.
 * ======================================================================
 *
 * Make POPS read raw (stored, 0x9300-byte) PSISOIMG blocks.
 *
 * POPS reads a raw block through popsman's sceMeAudio 0x3771229c, which
 * returns 0 without reading when the app's compiled SDK version is above
 * 3.02 (ours is): POPS then retries the read forever.  POPS's compressed
 * block read, sceMeAudio 0x30be34e4, is the same seek + read with the length
 * as a fourth argument and has no such check.  POPS calls the raw read from
 * one place in every 6.61 build:
 *
 *     lw   a0,0x3e40(gp)
 *     jal  <0x3771229c stub>      <- site
 *     move a2,s0
 *     ori  t3,zero,0x9300
 *
 * and the 0x30be34e4 stub is the one just before it (stub - 8).  Point the
 * site at raw_read(), which calls that stub with length 0x9300.
 *
 * Call it after scePopsManLoadModule and before POPS reads the disc.  A
 * jal-to-stub site is rewritten into an inline syscall the first time POPS
 * makes it, so the pattern is only there before then.  raw_read calls the
 * stub with jalr, which POPS's lazy binder leaves alone.
 *
 * PS Vita (Adrenaline; pop-fe issue #322): its POPS is another build.  The
 * loop that prepares the disc index lacks the PSP's
 *
 *     li   a2,0x9300 ... beq a0,a2   -> entry+0x18 = -1 (raw)
 *
 * so the raw read above is never used: a raw block is read like a compressed
 * one and "decompressed" into garbage.  Its stubs are also in another order.
 * When that check is missing, hook the LZRC decoder call instead: the whole
 * block is in memory by then, so raw_decode() copies it if its index entry
 * says 0x9300 bytes, and calls POPS's decoder if not.
 */
#include <pspkernel.h>
#include "diag.h"

#define W_LW_A0  0x8f843e40	/* lw a0,0x3e40(gp) */
#define W_MOVE   0x02003021	/* move a2,s0 */
#define W_ORI    0x340b9300	/* ori t3,zero,0x9300 */

/* the PSP's raw check in the disc index loop */
#define W_IDX0   0x34069300	/* li a2,0x9300 */
#define W_IDX1   0x8c6a4000	/* lw t2,0x4000(v1) */

/* the decoder call, as in lzrcfix.c */
#define W_LW_A2   0x8e66000c	/* lw a2,12(s3) */
#define W_MOVE_A1 0x02002821	/* move a1,s0 */
#define W_LI_A0   0x34049300	/* li a0,0x9300 */

#define DISC_INDEX 0x09e84000	/* POPS's copy, 32 bytes per block */

/* mkblob.py checks for this tag: keep it */
const char rawfix_tag[] __attribute__((used)) = "pop-fe RAWFIX v1";

typedef int (*rd_fn)(u32 h, void *dst, u32 off, u32 len);
static rd_fn g_rd;
static volatile int g_raw_calls;

static int raw_read(u32 h, void *dst, u32 off)
{
	g_raw_calls++;
	return g_rd(h, dst, off, 0x9300);
}

typedef int (*dec_fn)(u32 size, const u8 *src, u8 *dst);
static dec_fn g_dec;
static int g_raw_mode;

int raw_decode_entry(u32 size, const u8 *src, u8 *dst);	/* rawentry.S */

/*
 * PS Vita: called in place of POPS's decoder, through raw_decode_entry, which
 * adds the reader's s6: the first disc sector wanted.  0x92ff is what the
 * decoder returns for a whole block.
 */
int raw_decode(u32 size, const u8 *src, u8 *dst, u32 sector)
{
	const u8 *e = (const u8 *)(DISC_INDEX + (sector >> 4) * 32);
	int i;

	if (*(const u16 *)(e + 4) != 0x9300)
		return g_dec(size, src, dst);
	g_raw_calls++;
	if (((u32)src | (u32)dst) & 3) {
		for (i = 0; i < 0x9300; i++)
			dst[i] = src[i];
	} else {
		for (i = 0; i < 0x9300; i += 4)
			*(u32 *)(dst + i) = *(const u32 *)(src + i);
	}
	return 0x92ff;
}

/* 1 raw read redirected (PSP), 2 decoder call hooked (PS Vita), 0 neither */
int raw_mode(void)
{
	return g_raw_mode;
}

static int hook_decoder(u32 text, u32 size)
{
	u32 a, site = 0, t;
	int hits = 0;

	for (a = text; a + 16 <= text + size; a += 4) {
		if (_lw(a) == W_LW_A2 && _lw(a + 4) == W_MOVE_A1 &&
		    (_lw(a + 8) >> 26) == 3 && _lw(a + 12) == W_LI_A0) {
			site = a + 8;
			hits++;
		}
	}
	if (hits != 1)
		return -5;
	t = ((_lw(site) & 0x03ffffff) << 2) | (site & 0xf0000000);
	/* must be POPS's own decoder: lzrc_install() has put it back */
	if (t < text || t >= text + size || _lw(t) != 0x27bdf590)
		return -6;

	g_dec = (dec_fn)t;
	g_raw_mode = 2;
	_sw(0x0c000000 | (((u32)raw_decode_entry >> 2) & 0x03ffffff), site);
	sceKernelDcacheWritebackRange((void *)site, 4);
	sceKernelIcacheInvalidateRange((void *)site, 4);
	return site - text;
}

int raw_calls(void)
{
	return g_raw_calls;
}

/*
 * >= 0: offset of the patched site in POPS text
 * -1 POPS not found, -2 no site (or already bound), -3 more than one site,
 * -4 no jal to the read stub, -5 (PS Vita) no decoder call or more than one,
 * -6 (PS Vita) the call does not go to POPS's decoder
 */
int raw_install(void)
{
	SceKernelModuleInfo mi;
	u32 text, size, a, site = 0, t, rd;
	int hits = 0, rdjal = 0, idx = 0;

	if (pops_find(&mi) < 0)
		return -1;
	text = mi.text_addr;
	size = mi.text_size;

	for (a = text; a + 8 <= text + size; a += 4)
		if (_lw(a) == W_IDX0 && _lw(a + 4) == W_IDX1)
			idx++;
	if (idx == 0)
		return hook_decoder(text, size);

	for (a = text + 4; a + 12 <= text + size; a += 4) {
		if ((_lw(a) >> 26) == 3 && _lw(a - 4) == W_LW_A0 &&
		    _lw(a + 4) == W_MOVE && _lw(a + 8) == W_ORI) {
			if (!site)
				site = a;
			hits++;
		}
	}
	if (hits == 0)
		return -2;
	if (hits > 1)
		return -3;

	t = ((_lw(site) & 0x03ffffff) << 2) | (site & 0xf0000000);
	rd = t - 8;
	for (a = text; a + 4 <= text + size; a += 4)
		if (_lw(a) == (0x0c000000 | ((rd >> 2) & 0x03ffffff)))
			rdjal++;
	if (rdjal == 0)
		return -4;

	g_rd = (rd_fn)rd;
	g_raw_mode = 1;
	_sw(0x0c000000 | (((u32)raw_read >> 2) & 0x03ffffff), site);
	sceKernelDcacheWritebackRange((void *)site, 4);
	sceKernelIcacheInvalidateRange((void *)site, 4);
	return site - text;
}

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
 *    3. no other patch touching the site.
 *  Check: LAUNCH.TXT says raw_install=<site offset> (>= 0), and README.md
 *  in this folder lists every base feature.  mkblob.py refuses a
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
 */
#include <pspkernel.h>
#include "diag.h"

#define W_LW_A0  0x8f843e40	/* lw a0,0x3e40(gp) */
#define W_MOVE   0x02003021	/* move a2,s0 */
#define W_ORI    0x340b9300	/* ori t3,zero,0x9300 */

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

int raw_calls(void)
{
	return g_raw_calls;
}

static int streq(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

/*
 * >= 0: offset of the patched site in POPS text
 * -1 POPS not found, -2 no site (or already bound), -3 more than one site,
 * -4 no jal to the read stub
 */
int raw_install(void)
{
	SceUID mods[64];
	SceKernelModuleInfo mi;
	u32 text = 0, size = 0, a, site = 0, t, rd;
	int n, i, hits = 0, rdjal = 0;

	if (sceKernelGetModuleIdList(mods, sizeof(mods), &n) < 0)
		return -1;
	for (i = 0; i < n && i < 64; i++) {
		mi.size = sizeof(mi);
		if (sceKernelQueryModuleInfo(mods[i], &mi) >= 0 &&
		    streq(mi.name, "pops")) {
			text = mi.text_addr;
			size = mi.text_size;
			break;
		}
	}
	if (!text)
		return -1;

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
	_sw(0x0c000000 | (((u32)raw_read >> 2) & 0x03ffffff), site);
	sceKernelDcacheWritebackRange((void *)site, 4);
	sceKernelIcacheInvalidateRange((void *)site, 4);
	return site - text;
}

/*
 * ======================================================================
 *  BASE FEATURE - EVERY DATA.PSP POP-FE SHIPS MUST KEEP THIS.
 *
 *  LZRC EBOOTs (Sony's format, the one the PS3 needs) only play if POPS
 *  decodes disc blocks with its own LZRC decoder.  A CFW's popcorn
 *  (ARK, PRO) rewrites that one call to sceKernelDeflateDecompress for
 *  every unsigned EBOOT, and on LZRC data that hard-locks the PSP.  This
 *  puts the call back, in user mode, with no CFW API.
 *
 *  Any change to the launcher (savestates, debugger, menu patches, a new
 *  POPS build) must keep:
 *    1. lzrc_install() called after scePopsManLoadModule returns and
 *       before main.c does any I/O or lets POPS run (main.c holds
 *       priority 0x10 across the two): popcorn has patched POPS by then,
 *       and POPS has not read the disc yet;
 *    2. main.c leaving POPS (exit to the XMB) when it fails on an LZRC
 *       EBOOT, instead of letting the PSP lock up;
 *    3. no other patch touching the site.
 *  Check: LAUNCH.TXT says lzrc_install= 0 (already POPS's decoder, no
 *  popcorn) or 1 (put back).  README.md in this folder lists every base
 *  feature.  mkblob.py refuses a DATA.PSP without the LZRCFIX tag.
 *  This replaces POPFEK.PRX, the ARK-only kernel helper (flag bit0).
 * ======================================================================
 *
 * The site, in every 6.61 POPS build (01g-03g +0xdb70, 04g-11g +0xdbe0):
 *
 *     lw   a2,12(s3)          0x8e66000c
 *     move a1,s0              0x02002821
 *     jal  <lzrc decoder>     <- site; popcorn: jal <scePopsMan stub>
 *     li   a0,0x9300          0x34049300
 *
 * The decoder starts "addiu sp,sp,-0xa70; sw s2,0xa68(sp)", once per
 * build (01g-03g +0xe02c, 04g-11g +0xe0ac).
 *
 * If POPS has already made the redirected call, its lazy import binder has
 * turned the jal + delay slot into "li a0,0x9300; syscall": that is put
 * back too.
 */
#include <pspkernel.h>
#include "diag.h"

#define W_LW_A2   0x8e66000c	/* lw a2,12(s3) */
#define W_MOVE_A1 0x02002821	/* move a1,s0 */
#define W_LI_A0   0x34049300	/* li a0,0x9300 */
#define W_DEC0    0x27bdf590	/* addiu sp,sp,-0xa70 */
#define W_DEC1    0xafb20a68	/* sw s2,0xa68(sp) */

/* mkblob.py checks for this tag: keep it */
const char lzrcfix_tag[] __attribute__((used)) = "pop-fe LZRCFIX v1";

static int streq(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

static u32 jal_to(u32 dst)
{
	return 0x0c000000 | ((dst >> 2) & 0x03ffffff);
}

/*
 * 0 the site already calls POPS's decoder, 1 put back,
 * -1 POPS not found, -2 no site, -3 more than one site,
 * -4 no decoder, -5 more than one decoder, -6 site in an unknown state
 */
int lzrc_install(void)
{
	SceUID mods[64];
	SceKernelModuleInfo mi;
	u32 text = 0, size = 0, a, site = 0, dec = 0, w;
	int n, i, nsite = 0, ndec = 0;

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

	for (a = text; a + 16 <= text + size; a += 4) {
		w = _lw(a);
		if (w == W_LW_A2 && _lw(a + 4) == W_MOVE_A1 &&
		    (_lw(a + 12) == W_LI_A0 || _lw(a + 8) == W_LI_A0)) {
			if (!site)
				site = a + 8;
			nsite++;
		}
		if (w == W_DEC0 && _lw(a + 4) == W_DEC1) {
			if (!dec)
				dec = a;
			ndec++;
		}
	}
	if (nsite == 0)
		return -2;
	if (nsite > 1)
		return -3;
	if (ndec == 0)
		return -4;
	if (ndec > 1)
		return -5;

	if (_lw(site) == jal_to(dec) && _lw(site + 4) == W_LI_A0)
		return 0;

	if ((_lw(site) >> 26) == 3 && _lw(site + 4) == W_LI_A0) {
		/* popcorn's jal into the import stub */
		_sw(jal_to(dec), site);
	} else if (_lw(site) == W_LI_A0 &&
		   (_lw(site + 4) & 0xfc00003f) == 0x0000000c) {
		/* already bound: "li a0,0x9300; syscall" */
		_sw(jal_to(dec), site);
		_sw(W_LI_A0, site + 4);
	} else {
		return -6;
	}
	sceKernelDcacheWritebackRange((void *)site, 8);
	sceKernelIcacheInvalidateRange((void *)site, 8);
	return 1;
}

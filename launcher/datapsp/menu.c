/*
 * "Savestates" entry in POPS's PS-button menu (launcher flag bit4).
 *
 * Offsets are for the POPS that ARK runs on the PSP-1000 (module info at
 * text+0x3d694), found in the ssdiag5 menu dump.  Every word we patch is
 * checked first; on any mismatch nothing is patched.
 *
 * POPS's main menu is a list of at most 8 items built once at boot by
 * add_item(label, action, pos), with 8-slot arrays indexed by position,
 * by label and by action%10.  The highlighted item's action is the menu
 * state; states 3..87 go through one logic and two draw jump tables.
 *
 * - The last add_item call of the menu init is redirected: if Screenshot
 *   (label 7, action 37) is not in the list, add label 7 as "Savestates",
 *   state ST_SS (17, %10 == 7, a no-op state).  POPS lays out 7 items.
 * - X on ST_SS swaps the list for two items, labels 0/1 re-rendered as
 *   "Save State" (ST_SAVE 60) / "Load State" (ST_LOAD 61); O goes back.
 * - The logic table sends our states to the shared main-item case; the
 *   draw tables copy the cases that highlight labels 7, 0 and 1.
 */
#include <pspkernel.h>
#include <psputils.h>
#include "diag.h"

#define ST_SS		17
#define ST_SAVE		60
#define ST_LOAD		61

#define OFF_ADD_ITEM	0x284ec
#define OFF_ADD_CALL	0x29e00	/* jal add_item(5, 21, n): Reset Game */
#define OFF_CLOSE	0x24fd8
#define OFF_BACK_CALL	0x30f58	/* jal close(state) in the main-item case */
#define OFF_X3		0x30fa8	/* bne a0,v0(3) -> end, then j case3 */
#define OFF_CASE3	0x3102c
#define OFF_X46		0x30fe4	/* bnel a0,v0(46) -> end, then j case46 */
#define OFF_CASE46	0x3108c
#define OFF_GENERIC	0x30f3c	/* the shared main-item case */
#define OFF_NOOP	0x33708	/* no-op case */
#define OFF_END		0x3370c	/* after the switch */
#define OFF_LBL7_BEQ	0x2540c	/* draw: beq s3,7 (screenshot enable test) */
#define OFF_RENDER	0x369e8	/* render a label into its texture */
#define OFF_JT_LOGIC	0xfe988
#define OFF_JT_DRAWA	0xfe658
#define OFF_JT_DRAWB	0xfe7ac
#define OFF_DRAWTAB	0xfd840	/* {tex, width} per label */
#define OFF_STRTAB	0xf3d04	/* {len, ptr} per string, 87 per language */
#define OFF_LANG	0x163610
#define OFF_STATE	0x14d090
#define OFF_COUNT	0x14d098
#define OFF_REV		0x14ecd0	/* action%10 -> pos */
#define OFF_L2P		0x14ecf0	/* label -> pos */
#define OFF_P2L		0x14ed10	/* pos -> label */
#define OFF_ACT		0x14ed30	/* pos -> action */

int ss_setjmp(u32 *ctx) __attribute__((returns_twice));
void ss_add_tramp(void);
void ss_xtramp(void);
u32 g_x_v0, g_x_end;		/* used by ss_xtramp */

static u32 T;			/* POPS text */
static int g_added, g_sub;
static u32 g_bak[4][8], g_bak_count;

static const u16 s_ss[] = { 'S','a','v','e','s','t','a','t','e','s',0 };
static const u16 s_save[] = { 'S','a','v','e',' ','S','t','a','t','e',0 };
static const u16 s_load[] = { 'L','o','a','d',' ','S','t','a','t','e',0 };

#define W(off)	(*(volatile u32 *)(T + (off)))

static u32 jtarget(u32 pc, u32 w)
{
	return (pc & 0xf0000000) | ((w & 0x03ffffff) << 2);
}

static u32 jal_to(u32 dst) { return 0x0c000000 | ((dst >> 2) & 0x03ffffff); }
static u32 j_to(u32 dst) { return 0x08000000 | ((dst >> 2) & 0x03ffffff); }

static u32 beq_a0_v0(u32 pc, u32 dst)
{
	return 0x10820000 | (((dst - (pc + 4)) >> 2) & 0xffff);
}

static int add_item(int label, int action, int pos)
{
	return ((int (*)(int, int, int))(T + OFF_ADD_ITEM))(label, action, pos);
}

static void pops_close(int state)
{
	((void (*)(int))(T + OFF_CLOSE))(state);
}

static int render(int label, u32 len, const void *ptr)
{
	struct {
		u32 tex;
		u16 w, h;
		u32 len, ptr;
		u32 out[4];
	} l;
	int i;

	for (i = 0; i < 4; i++)
		l.out[i] = 0;
	l.tex = W(OFF_DRAWTAB + 8 * label);
	l.w = W(OFF_DRAWTAB + 8 * label + 4);
	l.h = 32;
	l.len = len;
	l.ptr = (u32)ptr;
	return ((int (*)(void *))(T + OFF_RENDER))(&l);
}

/* label textures: 8 bpp, width x 32 (label 0: 256, label 1: 512) */
#define TEX_MAX (512 * 32)
static u8 g_tex_orig[2][TEX_MAX], g_tex_sub[2][TEX_MAX];
static int g_have_sub_tex;

/* save = 1: texture -> buf, else buf -> texture */
static void tex_copy(u8 *buf, int label, int save)
{
	u8 *tex = (u8 *)W(OFF_DRAWTAB + 8 * label);
	u32 n = W(OFF_DRAWTAB + 8 * label + 4) * 32, i;

	if (n > TEX_MAX)
		n = TEX_MAX;
	for (i = 0; i < n; i++) {
		if (save)
			buf[i] = tex[i];
		else
			tex[i] = buf[i];
	}
	if (!save)
		sceKernelDcacheWritebackRange(tex, n);
}

static u32 ulen(const u16 *s)
{
	u32 n = 0;

	while (s[n])
		n++;
	return n;
}

/* POPS's own string id in the current language */
static void __attribute__((unused)) pops_string(int id, u32 *len, u32 *ptr)
{
	u32 e = T + OFF_STRTAB + W(OFF_LANG) * 696 + 8 * id;

	*len = *(u32 *)e;
	*ptr = *(u32 *)(e + 4);
}

/* replaces the init's last add_item; a3 = the init's sp (ss_add_tramp) */
int ss_add_c(int label, int action, int pos, u32 isp)
{
	int n = add_item(label, action, pos), i;

	for (i = 0; i < n; i++)
		if (W(OFF_P2L + 4 * i) == 7)
			return n;	/* Screenshot uses label 7 */
	if (n >= 8)
		return n;
	/* the init's label 7 struct is at sp+0xadc: {tex, w, h, len, ptr} */
	*(u32 *)(isp + 0xae4) = ulen(s_ss);
	*(u32 *)(isp + 0xae8) = (u32)s_ss;
	n = add_item(7, ST_SS, n);
	W(OFF_LBL7_BEQ) = 0;	/* draw label 7 enabled, not as Screenshot */
	sceKernelDcacheWritebackAll();
	sceKernelIcacheInvalidateAll();
	g_added = n;
	return n;
}

static void sub_enter(void)
{
	int i;

	for (i = 0; i < 8; i++) {
		g_bak[0][i] = W(OFF_REV + 4 * i);
		g_bak[1][i] = W(OFF_L2P + 4 * i);
		g_bak[2][i] = W(OFF_P2L + 4 * i);
		g_bak[3][i] = W(OFF_ACT + 4 * i);
	}
	g_bak_count = W(OFF_COUNT);
	W(OFF_P2L) = 0;
	W(OFF_P2L + 4) = 1;
	W(OFF_ACT) = ST_SAVE;
	W(OFF_ACT + 4) = ST_LOAD;
	W(OFF_REV) = 0;		/* 60 % 10 */
	W(OFF_REV + 4) = 1;	/* 61 % 10 */
	W(OFF_L2P) = 0;
	W(OFF_L2P + 4) = 1;
	W(OFF_COUNT) = 2;
	/*
	 * Keep POPS's label pixels, and render ours only once: after a load,
	 * the font library's own state (not restored) and its buffers in POPS's
	 * heap (restored) disagree, and rendering then killed the PSP (ss2).
	 */
	tex_copy(g_tex_orig[0], 0, 1);
	tex_copy(g_tex_orig[1], 1, 1);
	if (!g_have_sub_tex) {
		ss_loghex("render_save", render(0, ulen(s_save), s_save));
		ss_loghex("render_load", render(1, ulen(s_load), s_load));
		tex_copy(g_tex_sub[0], 0, 1);
		tex_copy(g_tex_sub[1], 1, 1);
		g_have_sub_tex = 1;
	} else {
		tex_copy(g_tex_sub[0], 0, 0);
		tex_copy(g_tex_sub[1], 1, 0);
	}
	W(OFF_STATE) = ST_SAVE;
	g_sub = 1;
}

static void sub_exit(void)
{
	int i;

	for (i = 0; i < 8; i++) {
		W(OFF_REV + 4 * i) = g_bak[0][i];
		W(OFF_L2P + 4 * i) = g_bak[1][i];
		W(OFF_P2L + 4 * i) = g_bak[2][i];
		W(OFF_ACT + 4 * i) = g_bak[3][i];
	}
	W(OFF_COUNT) = g_bak_count;
	tex_copy(g_tex_orig[0], 0, 0);
	tex_copy(g_tex_orig[1], 1, 0);
	W(OFF_STATE) = ST_SS;
	g_sub = 0;
}

/* X pressed on one of our states (from ss_xtramp) */
void ss_x_c(int state)
{
	int r;

	if (state == ST_SS && !g_sub) {
		ss_log("sub_enter\n");
		ss_logflush();
		sub_enter();
		ss_log("sub_enter done\n");
		ss_logflush();
		return;
	}
	if (!g_sub)
		return;
	if (state == ST_SAVE) {
		ss_log("== menu save\n");
		ss_logflush();
		if (ss_setjmp(ss_ctx()) == 0) {
			r = ss_save();
			ss_loghex("menu_save", r);
		} else {
			ss_log("== resumed from load (menu)\n");
		}
		ss_logflush();
		sub_exit();
		ss_log("save/load: labels back\n");
		ss_logflush();
		pops_close(ST_SS);	/* back to the game */
		ss_log("save/load: menu closing\n");
		ss_logflush();
	} else if (state == ST_LOAD) {
		ss_log("== menu load\n");
		ss_logflush();
		r = ss_load();		/* returns only if refused */
		ss_loghex("load_refused", r);
		ss_logflush();
		sub_exit();
	}
}

/* replaces close(state) in the main-item case: O inside our list = back */
void ss_back_c(int state)
{
	if (g_sub && (state == ST_SAVE || state == ST_LOAD)) {
		sub_exit();
		return;
	}
	pops_close(state);
}

static int is_jal_to(u32 off, u32 dst_off)
{
	u32 w = W(off);

	return (w >> 26) == 3 && jtarget(T + off, w) == T + dst_off;
}

static int is_j_to(u32 off, u32 dst_off)
{
	u32 w = W(off);

	return (w >> 26) == 2 && jtarget(T + off, w) == T + dst_off;
}

/*
 * Right after POPS is loaded, before popsmain builds its menu.  Returns
 * 1 if patched, <0 if this POPS does not match (nothing patched).
 */
int ss_menu_install(u32 text)
{
	u32 lui3, lui46;

	T = text;
	lhex("menu_count_at_install", W(OFF_COUNT));
	if (!is_jal_to(OFF_ADD_CALL, OFF_ADD_ITEM) ||
	    W(OFF_ADD_CALL - 4) != 0x24050015 ||	/* li a1,21 */
	    W(OFF_ADD_CALL - 8) != 0x24040005)		/* li a0,5 */
		return -1;
	if (!is_jal_to(OFF_BACK_CALL, OFF_CLOSE))
		return -2;
	lui3 = W(OFF_X3 + 4);
	if (W(OFF_X3) != 0x148209d8 || (lui3 >> 16) != 0x3c02 ||
	    !is_j_to(OFF_X3 + 8, OFF_CASE3) || W(OFF_X3 + 12) != 0)
		return -3;
	lui46 = W(OFF_X46 + 4);
	if (W(OFF_X46) != 0x548209c9 || lui46 != lui3 ||
	    !is_j_to(OFF_X46 + 8, OFF_CASE46) || W(OFF_X46 + 12) != 0)
		return -4;
	if (W(OFF_LBL7_BEQ) != 0x1262003e)
		return -5;
	if (W(OFF_JT_LOGIC + 4 * (5 - 3)) != T + OFF_GENERIC ||
	    W(OFF_JT_LOGIC + 4 * (ST_SS - 3)) != T + OFF_NOOP ||
	    W(OFF_JT_LOGIC + 4 * (ST_SAVE - 3)) != T + OFF_NOOP ||
	    W(OFF_JT_LOGIC + 4 * (ST_LOAD - 3)) != T + OFF_NOOP)
		return -6;
	if (W(OFF_JT_DRAWA + 4 * (ST_SS - 3)) != W(OFF_JT_DRAWA + 4 * (ST_SAVE - 3)) ||
	    W(OFF_JT_DRAWB + 4 * (ST_SS - 3)) != W(OFF_JT_DRAWB + 4 * (ST_SAVE - 3)))
		return -7;
	if (W(OFF_COUNT) != 0)
		return -8;	/* the menu was already built: too late */

	g_x_v0 = (lui3 & 0xffff) << 16;
	g_x_end = T + OFF_END;

	/* logic: our states run the shared main-item case */
	W(OFF_JT_LOGIC + 4 * (ST_SS - 3)) = T + OFF_GENERIC;
	W(OFF_JT_LOGIC + 4 * (ST_SAVE - 3)) = T + OFF_GENERIC;
	W(OFF_JT_LOGIC + 4 * (ST_LOAD - 3)) = T + OFF_GENERIC;
	/* draw: highlight label 7 / 0 / 1 like Screenshot / Quit / Controller */
	W(OFF_JT_DRAWA + 4 * (ST_SS - 3)) = W(OFF_JT_DRAWA + 4 * (37 - 3));
	W(OFF_JT_DRAWA + 4 * (ST_SAVE - 3)) = W(OFF_JT_DRAWA + 4 * (5 - 3));
	W(OFF_JT_DRAWA + 4 * (ST_LOAD - 3)) = W(OFF_JT_DRAWA + 4 * (42 - 3));
	W(OFF_JT_DRAWB + 4 * (ST_SS - 3)) = W(OFF_JT_DRAWB + 4 * (37 - 3));
	W(OFF_JT_DRAWB + 4 * (ST_SAVE - 3)) = W(OFF_JT_DRAWB + 4 * (5 - 3));
	W(OFF_JT_DRAWB + 4 * (ST_LOAD - 3)) = W(OFF_JT_DRAWB + 4 * (42 - 3));
	/* X on an unmatched state < 21: case 3 stays, the rest -> ss_xtramp */
	W(OFF_X3) = beq_a0_v0(T + OFF_X3, T + OFF_CASE3);
	W(OFF_X3 + 8) = j_to((u32)ss_xtramp);
	W(OFF_X3 + 12) = lui3;
	/* X on an unmatched state >= 38: case 46 stays, the rest -> ss_xtramp */
	W(OFF_X46) = beq_a0_v0(T + OFF_X46, T + OFF_CASE46);
	W(OFF_X46 + 4) = 0;
	W(OFF_X46 + 8) = j_to((u32)ss_xtramp);
	W(OFF_X46 + 12) = 0;
	/* O */
	W(OFF_BACK_CALL) = jal_to((u32)ss_back_c);
	/* the menu init's last add_item */
	W(OFF_ADD_CALL) = jal_to((u32)ss_add_tramp);
	sceKernelDcacheWritebackAll();
	sceKernelIcacheInvalidateAll();
	return 1;
}

static int streq(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

/* POPS's text address, 0 if not loaded */
u32 ss_find_pops(void)
{
	SceUID mods[64];
	SceKernelModuleInfo mi;
	int n, i;

	if (sceKernelGetModuleIdList(mods, sizeof(mods), &n) < 0)
		return 0;
	for (i = 0; i < n && i < 64; i++) {
		mi.size = sizeof(mi);
		if (sceKernelQueryModuleInfo(mods[i], &mi) >= 0 &&
		    streq(mi.name, "pops"))
			return mi.text_addr;
	}
	return 0;
}

int ss_menu_added(void)
{
	return g_added;
}

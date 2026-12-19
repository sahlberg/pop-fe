/*
 * "Savestates" entry in POPS's PS-button menu (launcher flag bit4).
 *
 * Offsets are per POPS build (g_layouts).  Every word we patch is checked
 * first; if no build's checks pass, nothing is patched.
 *
 * POPS's main menu is a list of at most 8 items built once at boot by
 * add_item(label, action, pos), with 8-slot arrays indexed by position,
 * by label and by action%10.  The highlighted item's action is the menu
 * state; states 3..87 go through one logic and two draw jump tables.
 *
 * - The last add_item call of the menu init is redirected: if Screenshot
 *   (label 7, action 37) is not in the list, add label 7 as "Savestates",
 *   state ST_SS (17, %10 == 7, a no-op state).  POPS lays out 7 items.
 * - X on ST_SS swaps the list for two items, labels 3/1 re-rendered as
 *   "Save State" (ST_SAVE 60) / "Load State" (ST_LOAD 61); O goes back.
 * - X on either opens the slot picker, like POPS's own disc picker: the
 *   item reads "Save to  \xab Slot 2 \xbb", left/right picks one of NSLOT slots
 *   (the arrow disappears at either end), X saves or loads, O goes back.
 *   Left/right/up/down are hidden from POPS while picking (ss_pick_input).
 * - The logic table sends our states to the shared main-item case; the
 *   draw tables copy the cases that highlight labels 7, 3 and 1.
 *
 * Labels 1 and 3 are 512 px wide in every 6.61 build (0 is only 256).
 * Every text is rendered once, at the first sub_enter, which always comes
 * before any load: rendering after a load killed the PSP (ss2).
 */
#include <pspkernel.h>
#include <psputils.h>
#include <pspctrl.h>
#include "diag.h"

#define ST_SS		17
#define ST_SAVE		60
#define ST_LOAD		61
#define LBL_SAVE	3	/* Software Manual's label, 512 px */
#define LBL_LOAD	1	/* Controller Settings' label, 512 px */
#define NSLOT		4

/*
 * Where things are in each POPS build (offsets from its text address).
 * All are the 6.61 builds.  01g (PSP-1000) is from the ssdiag5 menu dump;
 * the rest were ported from it by launcher/port_menu_offsets.py and checked
 * against the decrypted modules: 03g (PSP-2000 and 3000: 02g is the same
 * file), 04g (PSP-3000), 07g (PSP-3000, and 09g, the same file), 11g
 * (PSP-E1000).  No 05g (PSP Go): it is not in the 6.61 updater.  The
 * install tries each table's checks.
 */
struct layout {
	const char *name;
	u32 add_item;	/* add_item(label, action, pos) */
	u32 add_call;	/* jal add_item(5, 21, n): Reset Game, last of the init */
	u32 close;	/* close(state) */
	u32 back_call;	/* jal close(state) in the main-item case */
	u32 x3;		/* bne a0,v0(3) -> end, then j case3 */
	u32 case3;
	u32 x46;	/* bnel a0,v0(46) -> end, then j case46 */
	u32 case46;
	u32 generic;	/* the shared main-item case */
	u32 noop;	/* no-op case */
	u32 end;	/* after the switch */
	u32 lbl7_beq;	/* draw: beq s3,7 (screenshot enable test) */
	u32 render;	/* render a label into its texture */
	u32 jt_logic, jt_drawa, jt_drawb;
	u32 drawtab;	/* {tex, width} per label */
	u32 strtab;	/* {len, ptr} per string, 87 per language */
	u32 lang;
	u32 state, count;
	u32 rev;	/* action%10 -> pos */
	u32 l2p;	/* label -> pos */
	u32 p2l;	/* pos -> label */
	u32 act;	/* pos -> action */
	u32 peek1, peek2;	/* ctrl peek calls that run only in the menu */
};

static const struct layout g_layouts[] = {
	{ "01g", 0x284ec, 0x29e00, 0x24fd8, 0x30f58, 0x30fa8, 0x3102c,
	  0x30fe4, 0x3108c, 0x30f3c, 0x33708, 0x3370c, 0x2540c, 0x369e8,
	  0xfe988, 0xfe658, 0xfe7ac, 0xfd840, 0xf3d04, 0x163610,
	  0x14d090, 0x14d098, 0x14ecd0, 0x14ecf0, 0x14ed10, 0x14ed30,
	  0x28010, 0x34c30 },
	{ "03g", 0x28af0, 0x2a404, 0x254e4, 0x31c3c, 0x31c8c, 0x31d10,
	  0x31cc8, 0x31d70, 0x31c20, 0x344f8, 0x344fc, 0x25918, 0x37a24,
	  0xffa98, 0xff768, 0xff8bc, 0xfe900, 0xf4dc4, 0x164710,
	  0x14e190, 0x14e198, 0x14fdd4, 0x14fdf4, 0x14fe14, 0x14fe34,
	  0x28614, 0x35c3c },
	{ "04g", 0x28b68, 0x2a47c, 0x2555c, 0x31cb4, 0x31d04, 0x31d88,
	  0x31d40, 0x31de8, 0x31c98, 0x34570, 0x34574, 0x25990, 0x37a9c,
	  0xffb08, 0xff7d8, 0xff92c, 0xfe970, 0xf4e34, 0x164790,
	  0x14e210, 0x14e218, 0x14fe54, 0x14fe74, 0x14fe94, 0x14feb4,
	  0x2868c, 0x35cb4 },
	{ "07g", 0x28b80, 0x2a494, 0x25574, 0x31ccc, 0x31d1c, 0x31da0,
	  0x31d58, 0x31e00, 0x31cb0, 0x34588, 0x3458c, 0x259a8, 0x37ab4,
	  0xffb28, 0xff7f8, 0xff94c, 0xfe990, 0xf4e54, 0x164790,
	  0x14e210, 0x14e218, 0x14fe54, 0x14fe74, 0x14fe94, 0x14feb4,
	  0x286a4, 0x35ccc },
	{ "11g", 0x28568, 0x29e7c, 0x25054, 0x30fd4, 0x31024, 0x310a8,
	  0x31060, 0x31108, 0x30fb8, 0x33784, 0x33788, 0x25488, 0x36a64,
	  0xfe9f8, 0xfe6c8, 0xfe81c, 0xfd8b0, 0xf3d74, 0x163690,
	  0x14d110, 0x14d118, 0x14ed50, 0x14ed70, 0x14ed90, 0x14edb0,
	  0x2808c, 0x34cac },
};
#define NLAYOUT (int)(sizeof(g_layouts) / sizeof(g_layouts[0]))

static const struct layout *L;	/* the one that matched */

#define OFF_ADD_ITEM	(L->add_item)
#define OFF_ADD_CALL	(L->add_call)
#define OFF_CLOSE	(L->close)
#define OFF_BACK_CALL	(L->back_call)
#define OFF_X3		(L->x3)
#define OFF_CASE3	(L->case3)
#define OFF_X46		(L->x46)
#define OFF_CASE46	(L->case46)
#define OFF_GENERIC	(L->generic)
#define OFF_NOOP	(L->noop)
#define OFF_END		(L->end)
#define OFF_LBL7_BEQ	(L->lbl7_beq)
#define OFF_RENDER	(L->render)
#define OFF_JT_LOGIC	(L->jt_logic)
#define OFF_JT_DRAWA	(L->jt_drawa)
#define OFF_JT_DRAWB	(L->jt_drawb)
#define OFF_DRAWTAB	(L->drawtab)
#define OFF_STRTAB	(L->strtab)
#define OFF_LANG	(L->lang)
#define OFF_STATE	(L->state)
#define OFF_COUNT	(L->count)
#define OFF_REV		(L->rev)
#define OFF_L2P		(L->l2p)
#define OFF_P2L		(L->p2l)
#define OFF_ACT		(L->act)

int ss_setjmp(u32 *ctx) __attribute__((returns_twice));
void ss_add_tramp(void);
void ss_xtramp(void);
u32 g_x_v0, g_x_end;		/* used by ss_xtramp */

static u32 T;			/* POPS text */
static int g_added, g_sub;
static int g_pick;		/* 0, or ST_SAVE / ST_LOAD while picking a slot */
static int g_pick_prev;		/* buttons at the last pick peek */
int g_slot;			/* 0..NSLOT-1: SSTATE<g_slot>.BIN */
static u32 g_bak[4][8], g_bak_count;

static const u16 s_ss[] = { 'S','a','v','e','s','t','a','t','e','s',0 };

/* ASCII -> the UTF-16 POPS's renderer takes; returns the length */
static u32 utf16(u16 *out, const char *s)
{
	u32 n = 0;

	while (s[n]) {
		out[n] = (u8)s[n];
		n++;
	}
	out[n] = 0;
	return n;
}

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

/*
 * POPS's settings block: the 0x400 bytes it keeps in CONFIG.BIN, in the
 * game's PSP/SAVEDATA folder.  close(state) stores state there as the
 * item to highlight next time (CFG_LAST), and every POPS, with or without
 * our launcher, starts its menu in that state.  A state only we know (17,
 * 60, 61) written there hangs every other build of the game the moment PS
 * is pressed (PSP-1000 and 3000, 2026-12-13).  So: never pass our states
 * to close(), and never leave one in the block.
 *
 * close() starts "bltz a0; ...; lui v0,hi; sw a0,lo(v0)" in every 6.61
 * build; the block's address comes from those two words.
 */
#define CFG_LAST	12
#define CFG_SIZE	0x400

u32 ss_cfg(void)
{
	u32 lui, sw;

	if (!L || W(OFF_CLOSE + 8) != 0x04800003)
		return 0;
	lui = W(OFF_CLOSE + 0x10);
	sw = W(OFF_CLOSE + 0x14);
	if ((lui & 0xffff0000) != 0x3c020000 || (sw & 0xffff0000) != 0xac440000)
		return 0;
	return ((lui & 0xffff) << 16) + (int)(short)(sw & 0xffff) - CFG_LAST;
}

u32 ss_cfg_size(void)
{
	return CFG_SIZE;
}

static int ours(int state)
{
	return state == ST_SS || state == ST_SAVE || state == ST_LOAD;
}

/* a stock state for state: the main list's first item if state is ours */
static int stock_state(int state)
{
	if (!ours(state))
		return state;
	return g_sub ? (int)g_bak[3][0] : (int)W(OFF_ACT);
}

/* replace one of our states in the settings block by a stock one */
void ss_cfg_sanitize(void)
{
	u32 c = ss_cfg();

	if (c && ours(*(volatile int *)(c + CFG_LAST)))
		*(volatile int *)(c + CFG_LAST) = stock_state(ST_SS);
}

/* render a label into its texture; *width = the text's width in texels */
static int render(int label, u32 len, const void *ptr, u32 *width)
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
	i = ((int (*)(void *))(T + OFF_RENDER))(&l);
	if (width)
		*width = l.out[0];
	return i;
}

/* label textures: 8 bpp, width x 32 (labels 1 and 3: 512) */
#define TEX_MAX (512 * 32)
static u8 g_tex_orig[2][TEX_MAX], g_tex_sub[2][TEX_MAX];
static u8 g_tex_pick[2][NSLOT][TEX_MAX];	/* [0] save, [1] load */
static u8 g_tex_empty[TEX_MAX], g_tex_bad[TEX_MAX];	/* load refused */
static u32 g_w_sub[2], g_w_pick[2][NSLOT], g_w_empty, g_w_bad;	/* text widths */
static int g_have_sub_tex;

/*
 * POPS draws each menu position as two GE sprites (the text and a copy
 * offset from it), 0x14 bytes each: {u, v, x, y, z} for two corners.  The
 * menu init sizes them to the text first rendered there, so a longer text
 * of ours was clipped to the main list's item at that position ("Save
 * Stat" in Quit Game's place).  While our list is up, positions 0 and 1
 * are widened to our texts, and put back by sub_exit.
 */
#define POSREC		0x28
static u32 g_posrec;		/* POPS's position records, 0 if not found */
static u8 g_posrec_bak[2][POSREC];

/*
 * Found from the code, so it needs no per-build offset: the draw case of
 * state 5 is "j f2" and f2 starts "jal drawlist", which sets up
 * "lui v0,hi; addiu s6,v0,lo" = the records (01g/03g/04g/07g/11g alike).
 */
static u32 find_posrec(void)
{
	u32 e = W(OFF_JT_DRAWA + 4 * (5 - 3)), w, t, f, a, x, hi = 0;
	int have = 0;

	w = *(u32 *)(e + 4);
	if ((w >> 26) != 2)
		return 0;
	t = jtarget(e + 4, w);
	w = *(u32 *)t;
	if ((w >> 26) != 3)
		return 0;
	f = jtarget(t, w);
	for (a = f; a < f + 0x100; a += 4) {
		x = *(u32 *)a;
		if ((x >> 16) == 0x3c02) {		/* lui v0,hi */
			hi = x & 0xffff;
			have = 1;
		} else if ((x >> 16) == 0x2456 && have) {	/* addiu s6,v0,lo */
			x = (hi << 16) + (u32)(int)(short)(x & 0xffff);
			return x > T && x < T + 0x400000 ? x : 0;
		}
	}
	return 0;
}

/* size the sprites of menu position pos to a text wpx texels wide */
static void set_width(int pos, u32 wpx)
{
	volatile short *r0 = (volatile short *)(g_posrec + POSREC * pos), *r;
	int k, u0;

	if (!g_posrec || !wpx || wpx > 512)
		return;
	u0 = r0[5];			/* the text's width now (u of corner 2) */
	if (u0 <= 0)
		return;
	for (k = 0; k < 2; k++) {
		r = r0 + 10 * k;	/* 0x14 bytes per sprite */
		r[7] = r[2] + (r[7] - r[2]) * (int)wpx / u0;	/* x2 */
		r[5] = r[5] * (int)wpx / u0;			/* u2 */
	}
}

static void posrec_save(void)
{
	int i, p;

	for (p = 0; g_posrec && p < 2; p++)
		for (i = 0; i < POSREC; i++)
			g_posrec_bak[p][i] = *(u8 *)(g_posrec + POSREC * p + i);
}

static void posrec_restore(void)
{
	int i, p;

	for (p = 0; g_posrec && p < 2; p++)
		for (i = 0; i < POSREC; i++)
			*(u8 *)(g_posrec + POSREC * p + i) = g_posrec_bak[p][i];
}

/* our list: Save State at position 0, Load State at 1 */
static void show_save(const u8 *tex, u32 w);
static void show_load(const u8 *tex, u32 w);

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

/* render text into label's texture, then copy it to buf; returns its width */
static u32 render_to(u8 *buf, int label, const char *text)
{
	static u16 w[64];
	u32 width = 0;
	int r = render(label, utf16(w, text), w, &width);

	if (r < 0)
		ss_loghex("render_failed", r);
	tex_copy(buf, label, 1);
	ss_loghex("render_width", width);
	return width;
}

static void show_save(const u8 *tex, u32 w)
{
	tex_copy((u8 *)tex, LBL_SAVE, 0);
	set_width(0, w);
}

static void show_load(const u8 *tex, u32 w)
{
	tex_copy((u8 *)tex, LBL_LOAD, 0);
	set_width(1, w);
}

/*
 * The picker text for slot s: "Save to  \xab Slot 2 \xbb", no arrow at the ends.
 * Not '<' and '>': POPS's text renderer stops at '<' (it takes it for the
 * start of a markup tag), so "Save to  < Slot 2 >" showed as "Save to <".
 */
static void pick_text(char *out, const char *verb, int s)
{
	const char *p;
	int n = 0;

	for (p = verb; *p; p++)
		out[n++] = *p;
	for (p = s > 0 ? "  \xab " : "     "; *p; p++)
		out[n++] = *p;
	for (p = "Slot "; *p; p++)
		out[n++] = *p;
	out[n++] = '1' + s;
	if (s < NSLOT - 1) {
		out[n++] = ' ';
		out[n++] = (char)0xbb;
	}
	out[n] = 0;
}

/* every label the save/load list can show (labels' own pixels kept by the caller) */
static void render_all(void)
{
	char t[48];
	int s;

	g_w_sub[0] = render_to(g_tex_sub[0], LBL_SAVE, "Save State");
	g_w_sub[1] = render_to(g_tex_sub[1], LBL_LOAD, "Load State");
	for (s = 0; s < NSLOT; s++) {
		pick_text(t, "Save to", s);
		g_w_pick[0][s] = render_to(g_tex_pick[0][s], LBL_SAVE, t);
		pick_text(t, "Load from", s);
		g_w_pick[1][s] = render_to(g_tex_pick[1][s], LBL_LOAD, t);
	}
	g_w_empty = render_to(g_tex_empty, LBL_LOAD, "This slot is empty");
	g_w_bad = render_to(g_tex_bad, LBL_LOAD, "Saved by another version");
	ss_log("render_all done\n");
}

/* show the picker for the item being picked, at g_slot */
static void pick_show(void)
{
	if (g_pick == ST_SAVE)
		show_save(g_tex_pick[0][g_slot], g_w_pick[0][g_slot]);
	else
		show_load(g_tex_pick[1][g_slot], g_w_pick[1][g_slot]);
}

static void pick_enter(int state)
{
	g_pick = state;
	g_pick_prev = ~0u;	/* ignore buttons already held */
	pick_show();
}

static void pick_exit(void)
{
	if (g_pick == ST_SAVE)
		show_save(g_tex_sub[0], g_w_sub[0]);
	else if (g_pick == ST_LOAD)
		show_load(g_tex_sub[1], g_w_sub[1]);
	g_pick = 0;
}

/*
 * From the menu's controller peek, on popsmain like the menu itself.
 * While picking: left/right change the slot, and the d-pad is hidden from
 * POPS so its cursor stays on the item being picked.
 */
void ss_pick_input(SceCtrlData *pad, int n)
{
	u32 b, press, dpad = PSP_CTRL_LEFT | PSP_CTRL_RIGHT | PSP_CTRL_UP | PSP_CTRL_DOWN;
	int i;

	if (!g_pick || n <= 0)
		return;
	b = pad[n - 1].Buttons;
	press = b & ~g_pick_prev;
	g_pick_prev = b;
	if ((press & PSP_CTRL_LEFT) && g_slot > 0) {
		g_slot--;
		pick_show();
	} else if ((press & PSP_CTRL_RIGHT) && g_slot < NSLOT - 1) {
		g_slot++;
		pick_show();
	}
	for (i = 0; i < n; i++)
		pad[i].Buttons &= ~dpad;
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
	W(OFF_P2L) = LBL_SAVE;
	W(OFF_P2L + 4) = LBL_LOAD;
	W(OFF_ACT) = ST_SAVE;
	W(OFF_ACT + 4) = ST_LOAD;
	W(OFF_REV) = 0;		/* 60 % 10 */
	W(OFF_REV + 4) = 1;	/* 61 % 10 */
	W(OFF_L2P + 4 * LBL_SAVE) = 0;
	W(OFF_L2P + 4 * LBL_LOAD) = 1;
	W(OFF_COUNT) = 2;
	/*
	 * Keep POPS's label pixels, and render ours only once: after a load,
	 * the font library's own state (not restored) and its buffers in POPS's
	 * heap (restored) disagree, and rendering then killed the PSP (ss2).
	 */
	tex_copy(g_tex_orig[0], LBL_SAVE, 1);
	tex_copy(g_tex_orig[1], LBL_LOAD, 1);
	if (!g_have_sub_tex) {
		render_all();
		g_have_sub_tex = 1;
	}
	posrec_save();
	show_save(g_tex_sub[0], g_w_sub[0]);
	show_load(g_tex_sub[1], g_w_sub[1]);
	W(OFF_STATE) = ST_SAVE;
	g_sub = 1;
	g_pick = 0;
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
	tex_copy(g_tex_orig[0], LBL_SAVE, 0);
	tex_copy(g_tex_orig[1], LBL_LOAD, 0);
	posrec_restore();
	W(OFF_STATE) = ST_SS;
	g_sub = 0;
	g_pick = 0;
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
	if (!g_pick) {			/* X on Save/Load State: pick a slot */
		if (state == ST_SAVE || state == ST_LOAD)
			pick_enter(state);
		return;
	}
	if (state != g_pick)
		return;
	ss_loghex("slot", g_slot);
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
		if (ss_cfg())
			ss_loghex("cfg_last_before", *(volatile u32 *)(ss_cfg() + CFG_LAST));
		ss_cfg_sanitize();
		ss_loghex("close_state", stock_state(ST_SS));
		pops_close(stock_state(ST_SS));	/* back to the game */
		ss_log("save/load: menu closing\n");
		ss_logflush();
	} else if (state == ST_LOAD) {
		ss_log("== menu load\n");
		ss_logflush();
		r = ss_load();		/* returns only if refused */
		ss_loghex("load_refused", r);
		ss_logflush();
		/* stay in the picker and say why: -1 = no file */
		if (r == -1)
			show_load(g_tex_empty, g_w_empty);
		else
			show_load(g_tex_bad, g_w_bad);
	}
}

/* replaces close(state) in the main-item case: O inside our list = back */
void ss_back_c(int state)
{
	if (g_sub && (state == ST_SAVE || state == ST_LOAD)) {
		if (g_pick)
			pick_exit();
		else
			sub_exit();
		return;
	}
	pops_close(stock_state(state));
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
/* branch at off: opcode and registers (hi16), and its target */
static int is_branch_to(u32 off, u32 hi16, u32 dst_off)
{
	u32 w = W(off);

	return (w & 0xffff0000) == hi16 &&
	       off + 4 + ((u32)(int)(short)(w & 0xffff) << 2) == dst_off;
}

/* 0 if every word layout L expects is there, else which check failed */
static int layout_check(void)
{
	u32 lui3, lui46;

	if (!is_jal_to(OFF_ADD_CALL, OFF_ADD_ITEM) ||
	    W(OFF_ADD_CALL - 4) != 0x24050015 ||	/* li a1,21 */
	    W(OFF_ADD_CALL - 8) != 0x24040005)		/* li a0,5 */
		return -1;
	if (!is_jal_to(OFF_BACK_CALL, OFF_CLOSE))
		return -2;
	lui3 = W(OFF_X3 + 4);
	if (!is_branch_to(OFF_X3, 0x14820000, OFF_END) || (lui3 >> 16) != 0x3c02 ||
	    !is_j_to(OFF_X3 + 8, OFF_CASE3) || W(OFF_X3 + 12) != 0)
		return -3;
	lui46 = W(OFF_X46 + 4);
	if (!is_branch_to(OFF_X46, 0x54820000, OFF_END) || lui46 != lui3 ||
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
	return 0;
}

int ss_menu_install(u32 text)
{
	u32 lui3;
	int i, r = -1;

	T = text;
	for (i = 0; i < NLAYOUT; i++) {
		L = &g_layouts[i];
		r = layout_check();
		lhex(L->name, r);
		if (r == 0)
			break;
	}
	if (r) {
		L = 0;
		return r;
	}
	g_posrec = find_posrec();
	lhex("posrec", g_posrec ? g_posrec - T : 0);
	lui3 = W(OFF_X3 + 4);
	g_x_v0 = (lui3 & 0xffff) << 16;
	g_x_end = T + OFF_END;

	/* logic: our states run the shared main-item case */
	W(OFF_JT_LOGIC + 4 * (ST_SS - 3)) = T + OFF_GENERIC;
	W(OFF_JT_LOGIC + 4 * (ST_SAVE - 3)) = T + OFF_GENERIC;
	W(OFF_JT_LOGIC + 4 * (ST_LOAD - 3)) = T + OFF_GENERIC;
	/* draw: highlight label 7 / 3 / 1 like Screenshot / Manual / Controller */
	W(OFF_JT_DRAWA + 4 * (ST_SS - 3)) = W(OFF_JT_DRAWA + 4 * (37 - 3));
	W(OFF_JT_DRAWA + 4 * (ST_SAVE - 3)) = W(OFF_JT_DRAWA + 4 * (4 - 3));
	W(OFF_JT_DRAWA + 4 * (ST_LOAD - 3)) = W(OFF_JT_DRAWA + 4 * (42 - 3));
	W(OFF_JT_DRAWB + 4 * (ST_SS - 3)) = W(OFF_JT_DRAWB + 4 * (37 - 3));
	W(OFF_JT_DRAWB + 4 * (ST_SAVE - 3)) = W(OFF_JT_DRAWB + 4 * (4 - 3));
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

/* POPS's text address, 0 if not loaded */
u32 ss_find_pops(void)
{
	SceKernelModuleInfo mi;

	return pops_find(&mi) < 0 ? 0 : mi.text_addr;
}

int ss_menu_added(void)
{
	return g_added;
}

/* is this ctrl peek call site (offset in POPS text) one of the menu's? */
int ss_menu_site(u32 site)
{
	return L && (site == L->peek1 || site == L->peek2);
}

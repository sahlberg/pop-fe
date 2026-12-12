/*
 * Savestate groundwork, diagnostics only (launcher flag bit2).
 *
 * After POPS is loaded, redirect a few of POPS's own import stubs (display
 * wait-vblank, frame buffer, controller peek) through counters, from user
 * mode: POPS's code is in user memory.  Once a second, append to SSDIAG.TXT
 * in the EBOOT folder: the counters per (function, POPS call site, thread)
 * and every thread's state.  Play, open the PS-button menu, continue: the
 * call sites that only run while the menu is open are the hook candidates,
 * and the thread states say whether POPS is quiet there.
 */
#include <pspkernel.h>
#include <pspdisplay.h>
#include <pspctrl.h>
#include <psputils.h>
#include "diag.h"

/* functions we watch: NID, name for the log */
#define FN_VBLANK_CB	0
#define FN_VBLANK	1
#define FN_SETFB	2
#define FN_PEEK		3
#define FN_EXIT		4
#define FN_VCOUNT	5
#define NFN		6

static const struct {
	const char *lib;
	u32 nid;
} g_fn[NFN] = {
	{ "sceDisplay", 0x46F186C3 },	/* sceDisplayWaitVblankStartCB */
	{ "sceDisplay", 0x984C27E7 },	/* sceDisplayWaitVblankStart */
	{ "sceDisplay", 0x289D82FE },	/* sceDisplaySetFrameBuf */
	{ "sceCtrl",    0x3A622550 },	/* sceCtrlPeekBufferPositive */
	{ "LoadExecForUser", 0x05572A5F },	/* sceKernelExitGame */
	{ "sceDisplay", 0x9C6EAAD7 },	/* sceDisplayGetVcount */
};

static u32 g_text, g_text_size;
unsigned int g_pops_text;
static u32 g_hooked[NFN];	/* stub address, 0 if not found */

#define NCNT 64
static struct {
	u32 fn, site;
	int tid;
	u32 count;
} g_cnt[NCNT];
static volatile u32 g_buttons, g_buttons_or;

static void count(u32 fn, u32 ra)
{
	int tid = sceKernelGetThreadId();
	u32 site = ra - 8 - g_text;	/* the jal, relative to POPS text */
	int i;

	for (i = 0; i < NCNT; i++) {
		if (g_cnt[i].count == 0) {
			g_cnt[i].fn = fn;
			g_cnt[i].site = site;
			g_cnt[i].tid = tid;
			g_cnt[i].count = 1;
			return;
		}
		if (g_cnt[i].fn == fn && g_cnt[i].site == site && g_cnt[i].tid == tid) {
			g_cnt[i].count++;
			return;
		}
	}
}

/* ---- dumps (flag bit3) ---- */
int g_dump;			/* set by main.c from flag bit3 */
static char g_dir_copy[256];
static volatile int g_menu_dumped;
static u32 g_dump_ms, g_dump_ret;

/* one line per MB to DUMPPROG.TXT, so a crash shows the address */
static void progress(u32 addr)
{
	char path[300], line[12];
	SceUID fd;
	int n = 0, i;

	while (g_dir_copy[n]) {
		path[n] = g_dir_copy[n];
		n++;
	}
	{
		const char *f = "DUMPPROG.TXT";
		while ((path[n++] = *f++))
			;
	}
	for (i = 0; i < 8; i++)
		line[i] = "0123456789abcdef"[(addr >> (28 - 4 * i)) & 0xf];
	line[8] = '\n';
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_APPEND, 0777);
	if (fd >= 0) {
		sceIoWrite(fd, line, 9);
		sceIoClose(fd);
	}
}

static int dump_region(const char *name, u32 addr, u32 len)
{
	char path[300];
	SceUID fd;
	int n = 0, w = -1;

	while (g_dir_copy[n]) {
		path[n] = g_dir_copy[n];
		n++;
	}
	while ((path[n++] = *name++))
		;
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
	if (fd < 0)
		return fd;
	progress(addr);
	/*
	 * Through a bounce buffer in our own RAM: handing the stick driver a
	 * VRAM address as the buffer powered the PSP off (ssdiag2).
	 */
	while (len) {
		static u32 bounce[0x4000];	/* 64 KB */
		u32 c = len > sizeof(bounce) ? sizeof(bounce) : len;
		u32 i;

		for (i = 0; i < c / 4; i++)
			bounce[i] = ((volatile u32 *)addr)[i];
		w = sceIoWrite(fd, bounce, c);
		if (w != (int)c)
			break;
		addr += c;
		len -= c;
		if ((addr & 0xfffff) == 0)
			progress(addr);
	}
	progress(0xd0e0d0e0);
	sceIoClose(fd);
	return w;
}

/* menu-loop controller sites, from the POPS layout menu.c matched (none
 * if savestates are off, so the flag-bit3 menu dump needs bit4 too) */
static int is_menu_site(u32 site)
{
	return ss_menu_site(site);
}

static int w_vblank_cb(void)
{
	count(FN_VBLANK_CB, (u32)__builtin_return_address(0));
	return sceDisplayWaitVblankStartCB();
}

static int w_vblank(void)
{
	count(FN_VBLANK, (u32)__builtin_return_address(0));
	return sceDisplayWaitVblankStart();
}

static int w_setfb(void *top, int width, int fmt, int sync)
{
	count(FN_SETFB, (u32)__builtin_return_address(0));
	return sceDisplaySetFrameBuf(top, width, fmt, sync);
}

static int w_peek(SceCtrlData *pad, int n)
{
	u32 ra = (u32)__builtin_return_address(0);
	int ret;

	count(FN_PEEK, ra);
	/*
	 * About 3 s into the first menu opening: dump user memory, VRAM and
	 * the scratchpad from popsmain itself while emulation is paused.
	 */
	if (g_dump && !g_menu_dumped && is_menu_site(ra - 8 - g_text)) {
		static int menu_frames;
		if (++menu_frames == 180) {
			u32 t0 = sceKernelGetSystemTimeLow();
			g_menu_dumped = 1;
			g_dump_ret = dump_region("MENUUSER.BIN", 0x08800000, 0x01800000);
			dump_region("MENUSPAD.BIN", 0x00010000, 0x4000);
			dump_region("MENUVRAM.BIN", 0x44000000, 0x200000);
			g_dump_ms = (sceKernelGetSystemTimeLow() - t0) / 1000;
			g_menu_dumped = 2;
		}
	}
	ret = sceCtrlPeekBufferPositive(pad, n);
	if (ret > 0) {
		g_buttons = pad[ret - 1].Buttons;
		g_buttons_or |= g_buttons;
	}
	if (g_ss && is_menu_site(ra - 8 - g_text))
		ss_menu_peek(pad, ret);
	return ret;
}

/*
 * POPS deciding to quit (back to the XMB): log who called, and the POPS
 * return addresses on the stack (a poor man's backtrace), then quit.
 */
static void w_exit(void)
{
	u32 ra = (u32)__builtin_return_address(0), sp, *p;
	int i, n = 0;

	__asm__ volatile("move %0, $sp" : "=r"(sp));
	ss_log("== POPS sceKernelExitGame\n");
	ss_loghex("exit_site", ra - 8 - g_text);
	ss_loghex("exit_thid", sceKernelGetThreadId());
	p = (u32 *)sp;
	for (i = 0; i < 2048 && n < 24; i++) {
		u32 w = p[i];
		if (w >= g_text + 8 && w < g_text + g_text_size) {
			ss_loghex("  bt", w - g_text);
			n++;
		}
	}
	ss_logflush();
	sceKernelExitGame();
}

/* POPS's frame clock, continued across a load (savestate.c g_vc_off) */
static unsigned int w_vcount(void)
{
	count(FN_VCOUNT, (u32)__builtin_return_address(0));
	return sceDisplayGetVcount() + g_vc_off;
}

static void *const g_wrap[NFN] = {
	w_vblank_cb, w_vblank, w_setfb, w_peek, w_exit, w_vcount
};

static int streq(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

/* ---- logging ---- */
static char dbuf[6144];
static int dlen;
static char g_path[300];

static void dputs(const char *s)
{
	while (*s && dlen < (int)sizeof(dbuf) - 1)
		dbuf[dlen++] = *s++;
}

static void dhex(u32 v, int digits)
{
	char b[9];
	int i;

	for (i = 0; i < digits; i++)
		b[i] = "0123456789abcdef"[(v >> (4 * (digits - 1 - i))) & 0xf];
	b[digits] = 0;
	dputs(b);
}

static void dflush(void)
{
	SceUID fd = sceIoOpen(g_path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_APPEND, 0777);

	if (fd >= 0) {
		sceIoWrite(fd, dbuf, dlen);
		sceIoClose(fd);
	}
	dlen = 0;
}

static int diag_thread(SceSize args, void *argp)
{
	SceUID ids[64];
	int sec, i, n, post = 0;

	/*
	 * Stop writing 30 s after the menu dump so the card LED goes quiet:
	 * the per-second append is what kept it blinking in ssdiag4.
	 */
	/* savestate mode: sleep until a load has restored memory, then 90 s */
	if (g_ss)
		while (!g_ss_logging)
			sceKernelDelayThread(200 * 1000);
	for (sec = 0; sec < (g_ss ? 90 : 180) && post < 30; sec++) {
		if (g_menu_dumped == 2)
			post++;
		sceKernelDelayThread(1000 * 1000);
		dputs("== t ");
		dhex(sec + 1, 4);
		dputs(" btn ");
		dhex(g_buttons, 8);
		dputs(" btn_or ");
		dhex(g_buttons_or, 8);
		dputs(" time ");
		dhex(sceKernelGetSystemTimeLow(), 8);
		if (g_menu_dumped) {
			dputs(" dump ");
			dhex(g_menu_dumped, 1);
			dputs(" ms ");
			dhex(g_dump_ms, 8);
			dputs(" ret ");
			dhex(g_dump_ret, 8);
		}
		dputs("\n");
		g_buttons_or = 0;
		/* cumulative counts: fn site tid count */
		for (i = 0; i < NCNT && g_cnt[i].count; i++) {
			dputs("c ");
			dhex(g_cnt[i].fn, 1);
			dputs(" ");
			dhex(g_cnt[i].site, 6);
			dputs(" ");
			dhex(g_cnt[i].tid, 8);
			dputs(" ");
			dhex(g_cnt[i].count, 8);
			dputs("\n");
		}
		/* threads: uid status prio waitType waitId name */
		if (sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids,
						sizeof(ids), &n) >= 0) {
			for (i = 0; i < n && i < 64; i++) {
				SceKernelThreadInfo ti;

				ti.size = sizeof(ti);
				if (sceKernelReferThreadStatus(ids[i], &ti) < 0)
					continue;
				dputs("T ");
				dhex(ids[i], 8);
				dputs(" ");
				dhex(ti.status, 2);
				dputs(" ");
				dhex(ti.currentPriority, 2);
				dputs(" ");
				dhex(ti.waitType, 2);
				dputs(" ");
				dhex(ti.waitId, 8);
				dputs(" ");
				ti.name[31] = 0;
				dputs(ti.name);
				dputs("\n");
			}
		}
		dflush();
	}
	dputs("== logger done\n");
	dflush();
	return sceKernelExitDeleteThread(0);
}

/* Returns the number of stubs hooked; logs each step through lputs/lhex */
int diag_install(const char *dir)
{
	SceUID mods[64];
	SceKernelModuleInfo mi;
	u32 a, modinfo = 0, stub_top, stub_end;
	int n, i, k, hooked = 0;
	SceUID th;

	if (sceKernelGetModuleIdList(mods, sizeof(mods), &n) < 0)
		return -1;
	for (i = 0; i < n && i < 64; i++) {
		mi.size = sizeof(mi);
		if (sceKernelQueryModuleInfo(mods[i], &mi) < 0)
			continue;
		if (streq(mi.name, "pops"))
			break;
	}
	if (i >= n || i >= 64) {
		lputs("diag: pops not found\n");
		return -2;
	}
	g_text = mi.text_addr;
	g_pops_text = g_text;
	g_text_size = mi.text_size;
	lhex("diag_pops_text", g_text);
	lhex("diag_pops_text_size", g_text_size);
	lhex("diag_pops_gp", mi.gp_value);

	/* POPS's SceModuleInfo: attr,ver,"pops",...,gp,ent_top,ent_end,stub_top,stub_end */
	for (a = g_text; a + 52 <= g_text + g_text_size; a += 4) {
		const char *nm = (const char *)(a + 4);
		if (nm[0] == 'p' && nm[1] == 'o' && nm[2] == 'p' && nm[3] == 's' &&
		    nm[4] == 0 && _lw(a + 32) == mi.gp_value) {
			modinfo = a;
			break;
		}
	}
	if (!modinfo) {
		lputs("diag: module info not found\n");
		return -3;
	}
	stub_top = _lw(modinfo + 44);
	stub_end = _lw(modinfo + 48);
	lhex("diag_modinfo_off", modinfo - g_text);
	lhex("diag_stub_top", stub_top);
	lhex("diag_stub_end", stub_end);

	for (a = stub_top; a < stub_end; ) {
		const char *lib = (const char *)_lw(a);
		u32 w2 = _lw(a + 8);
		u32 entsz = (w2 & 0xff) * 4;
		u32 nfunc = w2 >> 16;
		u32 *nids = (u32 *)_lw(a + 12);
		u32 stubs = _lw(a + 16);

		if (entsz == 0)
			entsz = 20;
		for (k = 0; k < (int)nfunc; k++) {
			int f;
			for (f = 0; f < NFN; f++) {
				if (nids[k] == g_fn[f].nid && streq(lib, g_fn[f].lib)) {
					u32 s = stubs + 8 * k;
					lhex("diag_fn", f);
					lhex("diag_stub_off", s - g_text);
					lhex("diag_stub_w0", _lw(s));
					lhex("diag_stub_w1", _lw(s + 4));
					g_hooked[f] = s;
				}
			}
		}
		a += entsz;
	}

	/* the log path, then hook, then the logger */
	for (n = 0; dir[n]; n++)
		g_path[n] = dir[n];
	{
		const char *f = "SSDIAG.TXT";
		while ((g_path[n++] = *f++))
			;
	}
	for (n = 0; dir[n] && n < 255; n++)
		g_dir_copy[n] = dir[n];
	g_dir_copy[n] = 0;
	/*
	 * No dump here: POPS is already booting, and a long dump at this point
	 * froze the PSP after the PS logo (ssdiag3).  The image from ssdiag2
	 * is complete.
	 */
	lhex("diag_pops_data_size", mi.data_size);
	lhex("diag_pops_bss_size", mi.bss_size);
	lputs("diag: patching stubs\n");
	lflush_now();	/* in case the write to POPS's text faults */
	for (i = 0; i < NFN; i++) {
		u32 s = g_hooked[i];
		if (!s)
			continue;
		_sw(0x08000000 | (((u32)g_wrap[i] >> 2) & 0x03ffffff), s);
		_sw(0, s + 4);
		sceKernelDcacheWritebackRange((void *)s, 8);
		sceKernelIcacheInvalidateRange((void *)s, 8);
		hooked++;
	}
	lhex("diag_hooked", hooked);

	if (g_ss)
		lhex("ss_init", ss_init(dir));
	/* in savestate mode the logger outranks POPS so a spinning popsmain
	 * cannot starve it; it sleeps until a load (g_ss_logging) */
	th = sceKernelCreateThread("ssdiag", diag_thread, g_ss ? 0x0f : 0x30, 0x2000,
				   PSP_THREAD_ATTR_USER, NULL);
	lhex("diag_thread", th);
	if (th >= 0)
		sceKernelStartThread(th, 0, NULL);
	return hooked;
}

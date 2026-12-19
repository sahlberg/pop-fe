/*
 * Savestate prototype 1 (launcher flag bit4, needs bit2 for the hooks).
 *
 * Runs inside the PS-button menu, on popsmain, from the controller-peek
 * hook: emulation is stopped there and the CD/memory card workers are idle.
 * Temporary controls while the menu is open: L+SQUARE saves, L+TRIANGLE
 * loads.  Both are hidden from POPS.
 *
 * Save: setjmp, then write SSTATE<slot>.BIN = header (with the context) + user
 * memory + scratchpad + VRAM.  Load: check the header, hand the file to the
 * "sswork" thread and wait on a semaphore without touching the stack
 * (ss_wait_jump); sswork copies the image back, skipping every module but
 * POPS and every thread stack but popsmain's, flushes the caches, signals;
 * popsmain then longjmps into the save-time menu frame.  Same boot only.
 */
#include <pspkernel.h>
#include <pspdisplay.h>
#include <pspctrl.h>
#include <psputils.h>
#include <pspge.h>
#include <pspthreadman.h>
#include "diag.h"

#define SS_MAGIC	0x30534650	/* "PFS0" */
#define SS_VERSION	3
#define SS_HDR		0x1000
#define SS_CTX_WORDS	32
#define NREG		3

int ss_setjmp(u32 *ctx) __attribute__((returns_twice));
void ss_longjmp(u32 *ctx, int val) __attribute__((noreturn));
void ss_wait_jump(SceUID sema, u32 *ctx);

static const struct { u32 addr, len; } g_reg[NREG] = {
	{ 0x08800000, 0x01800000 },	/* user memory (PSP-1000) */
	{ 0x00010000, 0x00004000 },	/* scratchpad */
	{ 0x44000000, 0x00200000 },	/* VRAM, uncached */
};

struct ss_hdr {
	u32 magic, version, hdr_size, pops_text, thid, nreg;
	u32 reg[NREG][2];
	u32 ctx[SS_CTX_WORDS];
	u32 fp[3];		/* popsmain, cdworker, mcworker UIDs */
	u32 time_lo, time_hi;	/* system time at save, for the log */
	u32 vcount;		/* POPS's vblank count at save (g_vc_off applied) */
};

/*
 * POPS keeps absolute vblank counts (sceDisplayGetVcount) as frame targets,
 * e.g. "wait until vcount >= N" at +0x118c8/+0x12530.  The counter restarts
 * at every boot, so after a load from an earlier-running boot POPS waited
 * until the new counter caught up (16 s, ss9).  diag.c hooks GetVcount and
 * adds this offset; a load sets it so POPS's count continues from the save.
 */
volatile int g_vc_off;

int g_ss;			/* set by main.c from flag bit4 */
volatile int g_ss_logging;	/* diag logger: start after a load */
static char g_ssdir[256];
static union {
	struct ss_hdr h;
	u8 pad[SS_HDR];
} g_hdr;
static u32 g_bounce[0x4000];	/* 64 KB */
static SceUID g_sema_go, g_sema_done, g_fd = -1;
static int g_latched;

#define NEXCL 96
static struct { u32 a, b; } g_excl[NEXCL];
static int g_nexcl;

/* ---- SSLOG.TXT ---- */
static char sbuf[8192];
static int slen;

static void sputs(const char *s)
{
	while (*s && slen < (int)sizeof(sbuf) - 1)
		sbuf[slen++] = *s++;
}

static void shex(const char *name, u32 v)
{
	char b[10];
	int i;

	for (i = 0; i < 8; i++)
		b[i] = "0123456789abcdef"[(v >> (28 - 4 * i)) & 0xf];
	b[8] = '\n';
	b[9] = 0;
	sputs(name);
	sputs("=");
	sputs(b);
}

static void path_of(char *path, const char *name)
{
	int n = 0;

	while (g_ssdir[n]) {
		path[n] = g_ssdir[n];
		n++;
	}
	while ((path[n++] = *name++))
		;
}

/* the file of the slot picked in the menu (menu.c): SSTATE0..3.BIN */
extern int g_slot;

static void slot_path(char *path)
{
	char name[12];
	const char *t = "SSTATE0.BIN";
	int i;

	for (i = 0; i < 12; i++)
		name[i] = t[i];
	name[6] = '0' + (g_slot & 3);
	path_of(path, name);
}

static void sflush(void)
{
	char path[300];
	SceUID fd;

	path_of(path, "SSLOG.TXT");
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_APPEND, 0777);
	if (fd >= 0) {
		sceIoWrite(fd, sbuf, slen);
		sceIoClose(fd);
	}
	slen = 0;
}

static u32 ms_since(u32 t0)
{
	return (sceKernelGetSystemTimeLow() - t0) / 1000;
}

/*
 * Kernel UIDs are stored all over POPS's memory.  They came out the same
 * on every boot (ss1-ss3), so a save from another boot can load as long
 * as POPS's threads got the same UIDs this time: check those three.
 */
static void boot_fp(u32 fp[3])
{
	static const char *const names[3] = { "popsmain", "cdworker", "mcworker" };
	SceUID ids[64];
	int n, i, k;

	fp[0] = fp[1] = fp[2] = 0;
	if (sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids,
					sizeof(ids), &n) < 0)
		return;
	for (i = 0; i < n && i < 64; i++) {
		SceKernelThreadInfo ti;

		ti.size = sizeof(ti);
		if (sceKernelReferThreadStatus(ids[i], &ti) < 0)
			continue;
		for (k = 0; k < 3; k++) {
			const char *a = ti.name, *b = names[k];

			while (*a && *a == *b)
				a++, b++;
			if (*a == *b)
				fp[k] = ids[i];
		}
	}
}

/* ---- save ---- */
int ss_save(void)
{
	char path[300];
	SceUID fd;
	u32 t0 = sceKernelGetSystemTimeLow();
	int r, w = 0;

	g_hdr.h.magic = SS_MAGIC;
	g_hdr.h.version = SS_VERSION;
	g_hdr.h.hdr_size = SS_HDR;
	g_hdr.h.pops_text = g_pops_text;
	g_hdr.h.thid = sceKernelGetThreadId();
	boot_fp(g_hdr.h.fp);
	{
		SceKernelSysClock c;

		sceKernelGetSystemTime(&c);
		g_hdr.h.time_lo = c.low;
		g_hdr.h.time_hi = c.hi;
	}
	g_hdr.h.vcount = sceDisplayGetVcount() + g_vc_off;
	g_hdr.h.nreg = NREG;
	for (r = 0; r < NREG; r++) {
		g_hdr.h.reg[r][0] = g_reg[r].addr;
		g_hdr.h.reg[r][1] = g_reg[r].len;
	}
	slot_path(path);
	shex("save_slot", g_slot);
	ss_log("save: opening\n");
	ss_logflush();
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
	shex("save_fd", fd);
	sflush();
	if (fd < 0)
		return fd;
	w = sceIoWrite(fd, &g_hdr, SS_HDR);
	for (r = 0; r < NREG && w >= 0; r++) {
		u32 addr = g_reg[r].addr, len = g_reg[r].len;

		/* through our own buffer: a VRAM buffer handed to the stick
		 * driver powered the PSP off (ssdiag2) */
		while (len) {
			u32 c = len > sizeof(g_bounce) ? sizeof(g_bounce) : len, i;

			for (i = 0; i < c / 4; i++)
				g_bounce[i] = ((volatile u32 *)addr)[i];
			w = sceIoWrite(fd, g_bounce, c);
			if (w != (int)c) {
				w = -1000 - r;
				break;
			}
			addr += c;
			len -= c;
		}
	}
	sceIoClose(fd);
	shex("save_ret", w);
	shex("save_ms", ms_since(t0));
	return w;
}

/* ---- load ---- */
static void excl_add(u32 a, u32 len)
{
	if (len && g_nexcl < NEXCL) {
		g_excl[g_nexcl].a = a;
		g_excl[g_nexcl].b = a + len;
		g_nexcl++;
	}
}

static void __attribute__((unused)) excl_build(void)
{
	SceUID ids[64];
	int n, i, j, self = sceKernelGetThreadId();

	g_nexcl = 0;
	/* every module but POPS, ours included */
	if (sceKernelGetModuleIdList(ids, sizeof(ids), &n) >= 0) {
		for (i = 0; i < n && i < 64; i++) {
			SceKernelModuleInfo mi;

			mi.size = sizeof(mi);
			if (sceKernelQueryModuleInfo(ids[i], &mi) < 0)
				continue;
			if (mi.text_addr == g_pops_text)
				continue;
			for (j = 0; j < mi.nsegment && j < 4; j++)
				excl_add(mi.segmentaddr[j], mi.segmentsize[j]);
			excl_add(mi.text_addr, mi.text_size + mi.data_size + mi.bss_size);
		}
	}
	/* every thread stack but popsmain's */
	if (sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids,
					sizeof(ids), &n) >= 0) {
		for (i = 0; i < n && i < 64; i++) {
			SceKernelThreadInfo ti;

			if (ids[i] == self)
				continue;
			ti.size = sizeof(ti);
			if (sceKernelReferThreadStatus(ids[i], &ti) < 0)
				continue;
			excl_add((u32)ti.stack, ti.stackSize);
		}
	}
	/* sort by start, then merge */
	for (i = 1; i < g_nexcl; i++)
		for (j = i; j > 0 && g_excl[j - 1].a > g_excl[j].a; j--) {
			u32 a = g_excl[j].a, b = g_excl[j].b;
			g_excl[j] = g_excl[j - 1];
			g_excl[j - 1].a = a;
			g_excl[j - 1].b = b;
		}
	for (i = 0, j = 0; i < g_nexcl; i++) {
		if (j && g_excl[i].a <= g_excl[j - 1].b) {
			if (g_excl[i].b > g_excl[j - 1].b)
				g_excl[j - 1].b = g_excl[i].b;
		} else {
			g_excl[j++] = g_excl[i];
		}
	}
	g_nexcl = j;
}

/*
 * Kernel UID translation.  A UID is (object slot << 7) | 7-bit counter;
 * POPS's objects get the same slots on every boot, the counters differ.
 * After a restore, a word that names a live object's slot with another
 * counter is that object's UID from the saving boot: replace it.
 */
#define NUID 256
static u32 g_uid[NUID];		/* live UIDs, sorted by slot */
static int g_nuid;
static u32 g_pd_lo, g_pd_hi;	/* POPS data+bss */
static int g_nx1, g_nx2, g_nxlog;

static int uidish(u32 w)
{
	return (w & 1) && w >= 0x01000000 && w < 0x04000000;
}

static void uid_build(void)
{
	static SceUID mids[256];	/* modules: as many as pops_find sees */
	SceUID ids[64];
	SceKernelModuleInfo mi;
	int t, n, i, j;

	g_nuid = 0;
	for (t = SCE_KERNEL_TMID_Thread; t <= SCE_KERNEL_TMID_VTimer; t++) {
		if (sceKernelGetThreadmanIdList(t, ids, sizeof(ids), &n) < 0)
			continue;
		for (i = 0; i < n && i < 64 && g_nuid < NUID; i++)
			g_uid[g_nuid++] = ids[i];
	}
	if (sceKernelGetModuleIdList(mids, sizeof(mids), &n) >= 0) {
		for (i = 0; i < n && i < 256 && g_nuid < NUID; i++) {
			g_uid[g_nuid++] = mids[i];
			mi.size = sizeof(mi);
			if (sceKernelQueryModuleInfo(mids[i], &mi) >= 0 &&
			    mi.text_addr == g_pops_text) {
				g_pd_lo = mi.text_addr + mi.text_size;
				g_pd_hi = g_pd_lo + mi.data_size + mi.bss_size;
			}
		}
	}
	for (i = 1; i < g_nuid; i++)
		for (j = i; j > 0 && (g_uid[j - 1] >> 7) > (g_uid[j] >> 7); j--) {
			u32 x = g_uid[j];
			g_uid[j] = g_uid[j - 1];
			g_uid[j - 1] = x;
		}
	g_nx1 = g_nx2 = g_nxlog = 0;
}

/* the live UID in w's slot, or 0 */
static u32 uid_live(u32 w)
{
	int lo = 0, hi = g_nuid - 1;
	u32 s = w >> 7;

	while (lo <= hi) {
		int m = (lo + hi) / 2;
		u32 ms = g_uid[m] >> 7;

		if (ms == s)
			return g_uid[m];
		if (ms < s)
			lo = m + 1;
		else
			hi = m - 1;
	}
	return 0;
}

static void xlog(const char *what, u32 a, u32 from, u32 to)
{
	if (g_nxlog++ >= 48)
		return;
	shex(what, a);
	shex("  from", from);
	shex("  to", to);
}

/* the value to restore at a, given the saved word v */
static u32 uid_fix(u32 a, u32 v)
{
	u32 u, c;

	if (!uidish(v))
		return v;
	u = uid_live(v);
	if (u && u != v) {
		g_nx1++;
		xlog("uid_live", a, v, u);
		return u;
	}
	/*
	 * Not a listable object (memory blocks, file handles): keep POPS's
	 * current one.  Its globals are in its data and in the scratchpad,
	 * which is POPS's gp area (event flag at gp+0x3e3c, ss8).
	 */
	if ((a >= g_pd_lo && a < g_pd_hi) || (a >= 0x00010000 && a < 0x00014000)) {
		c = *(volatile u32 *)a;
		if (uidish(c) && c != v && (c >> 7) == (v >> 7)) {
			g_nx2++;
			xlog("uid_kept", a, v, c);
			return c;
		}
	}
	return v;
}

/*
 * Restore only POPS's own memory: its module (text, data, bss) and
 * popsmain's stack, which POPS uses as its arena (PS1 RAM included).
 * Everything else in user memory belongs to system libraries (PAF, font,
 * dialogs) whose module data is not restored; rewinding their heaps to
 * another boot's contents killed the PSP (ss5, ss6).  Exclusions = the
 * gaps between those two ranges.
 */
static u32 g_inc[2][2];

static void excl_build_pops(void)
{
	SceKernelThreadInfo ti;
	u32 a[2], b[2], lo = g_reg[0].addr, hi = lo + g_reg[0].len;
	int i;

	/*
	 * Not POPS's text: the kernel writes this boot's syscall numbers into
	 * its import stubs at load time, and a load from another boot put the
	 * old ones back (ss7: died on the first import call after the load).
	 * Text is code and constants; our patches there are redone each boot.
	 */
	a[0] = g_pd_lo;
	b[0] = g_pd_hi;
	ti.size = sizeof(ti);
	sceKernelReferThreadStatus(sceKernelGetThreadId(), &ti);
	a[1] = (u32)ti.stack;
	b[1] = a[1] + ti.stackSize;
	if (a[1] < a[0]) {	/* sort */
		u32 t;
		t = a[0]; a[0] = a[1]; a[1] = t;
		t = b[0]; b[0] = b[1]; b[1] = t;
	}
	for (i = 0; i < 2; i++) {
		g_inc[i][0] = a[i];
		g_inc[i][1] = b[i];
	}
	g_nexcl = 0;
	excl_add(lo, a[0] - lo);
	if (a[1] > b[0])
		excl_add(b[0], a[1] - b[0]);
	if (hi > b[1])
		excl_add(b[1], hi - b[1]);
}

/* copy c bytes from the bounce buffer to dst, skipping excluded ranges */
/* region 0: user memory (exclusions + UIDs), 1: scratchpad (UIDs), 2: raw */
static void put_chunk(u32 dst, u32 c, int region)
{
	int use_excl = region == 0;
	u32 end = dst + c, a = dst;
	int i;

	while (a < end) {
		u32 stop = end;

		if (use_excl) {
			for (i = 0; i < g_nexcl; i++) {
				if (g_excl[i].b <= a)
					continue;
				if (g_excl[i].a <= a) {	/* inside one: skip it */
					a = g_excl[i].b < end ? g_excl[i].b : end;
					stop = 0;
					break;
				}
				if (g_excl[i].a < stop)
					stop = g_excl[i].a;
				break;
			}
			if (!stop)
				continue;
		}
		if (region <= 1) {
			for (; a < stop; a += 4)
				*(volatile u32 *)a =
					uid_fix(a, g_bounce[(a - dst) / 4]);
		} else {
			for (; a < stop; a += 4)
				*(volatile u32 *)a = g_bounce[(a - dst) / 4];
		}
	}
}

/*
 * POPS's settings block (menu.c ss_cfg) is kept as it is now, not as it
 * was at save time: a load must not roll back the user's settings, and
 * whatever is in the block can end up in CONFIG.BIN, which every build of
 * the game reads.
 */
static u32 g_cfg_keep[0x400 / 4];

static int ss_work(SceSize args, void *argp)
{
	for (;;) {
		u32 t0, cfg, cfgn, k;
		int r, rd = 0;

		if (sceKernelWaitSema(g_sema_go, 1, NULL) < 0)
			break;
		t0 = sceKernelGetSystemTimeLow();
		cfg = ss_cfg();
		cfgn = ss_cfg_size();
		if (cfgn > sizeof(g_cfg_keep))
			cfg = 0;
		for (k = 0; cfg && k < cfgn / 4; k++)
			g_cfg_keep[k] = ((volatile u32 *)cfg)[k];
		for (r = 0; r < NREG && rd >= 0; r++) {
			u32 addr = g_reg[r].addr, len = g_reg[r].len;

			while (len) {
				u32 c = len > sizeof(g_bounce) ? sizeof(g_bounce) : len;

				rd = sceIoRead(g_fd, g_bounce, c);
				if (rd != (int)c) {
					rd = -1000 - r;
					break;
				}
				put_chunk(addr, c, r);
				addr += c;
				len -= c;
			}
		}
		if (cfg) {
			int diff = 0;

			shex("cfg_live_last", g_cfg_keep[3]);
			shex("cfg_snap_last", ((volatile u32 *)cfg)[3]);
			for (k = 0; k < cfgn / 4; k++)
				diff += ((volatile u32 *)cfg)[k] != g_cfg_keep[k];
			shex("cfg_snap_diff_words", diff);
		}
		for (k = 0; cfg && k < cfgn / 4; k++)
			((volatile u32 *)cfg)[k] = g_cfg_keep[k];
		ss_cfg_sanitize();
		shex("cfg_kept", cfg);
		for (r = 0; r < SS_CTX_WORDS; r++)
			g_hdr.h.ctx[r] = uid_fix(0, g_hdr.h.ctx[r]);
		sceKernelDcacheWritebackInvalidateAll();
		sceKernelIcacheInvalidateAll();
		sceIoClose(g_fd);
		g_vc_off = (int)(g_hdr.h.vcount - sceDisplayGetVcount());
		g_ss_logging = 1;
		shex("vc_off", g_vc_off);
		shex("uid_live_fixed", g_nx1);
		shex("uid_kept", g_nx2);
		g_fd = -1;
		shex("load_read", rd);
		shex("load_ms", ms_since(t0));
		sceKernelSignalSema(g_sema_done, 1);
	}
	return 0;
}

/* Returns <0 if refused (nothing changed); does not return on success */
int ss_load(void)
{
	char path[300];
	struct ss_hdr *h = &g_hdr.h;
	u32 want = SS_HDR;
	int r, rh, size;

	slot_path(path);
	shex("load_slot", g_slot);
	g_fd = sceIoOpen(path, PSP_O_RDONLY, 0777);
	if (g_fd < 0)
		return -1;
	size = sceIoLseek32(g_fd, 0, PSP_SEEK_END);
	sceIoLseek32(g_fd, 0, PSP_SEEK_SET);
	rh = sceIoRead(g_fd, &g_hdr, SS_HDR);
	for (r = 0; r < NREG; r++)
		want += g_reg[r].len;
	shex("load_size", size);
	if (rh != SS_HDR || h->magic != SS_MAGIC || h->version != SS_VERSION ||
	    size != (int)want) {
		sceIoClose(g_fd);
		g_fd = -1;
		return -2;
	}
	{
		u32 fp[3];
		SceKernelSysClock c;

		boot_fp(fp);
		sceKernelGetSystemTime(&c);
		shex("save_pops_text", h->pops_text);
		shex("save_fp0", h->fp[0]);
		shex("save_fp1", h->fp[1]);
		shex("save_fp2", h->fp[2]);
		shex("now_fp0", fp[0]);
		shex("now_fp1", fp[1]);
		shex("now_fp2", fp[2]);
		shex("save_time_hi", h->time_hi);
		shex("save_time_lo", h->time_lo);
		shex("now_time_hi", c.hi);
		shex("now_time_lo", c.low);
		if (h->pops_text != g_pops_text) {	/* other launcher build */
			sceIoClose(g_fd);
			g_fd = -1;
			return -4;
		}
		/* same slots = same boot layout; counters are translated */
		if ((fp[0] >> 7) != (h->fp[0] >> 7) || (fp[1] >> 7) != (h->fp[1] >> 7) ||
		    (fp[2] >> 7) != (h->fp[2] >> 7) || !fp[0] || !fp[1] || !fp[2]) {
			sceIoClose(g_fd);
			g_fd = -1;
			return -3;
		}
	}
	uid_build();		/* also finds POPS's data+bss end */
	excl_build_pops();
	shex("inc0_a", g_inc[0][0]);
	shex("inc0_b", g_inc[0][1]);
	shex("inc1_a", g_inc[1][0]);
	shex("inc1_b", g_inc[1][1]);
	shex("uids", g_nuid);
	shex("pops_data_lo", g_pd_lo);
	shex("pops_data_hi", g_pd_hi);
	for (r = 0; r < g_nexcl; r++) {
		shex("excl_a", g_excl[r].a);
		shex("excl_b", g_excl[r].b);
	}
	shex("ctx_sp", h->ctx[9]);
	shex("ctx_ra", h->ctx[10]);
	sputs("load: restoring\n");
	sflush();		/* before anything is overwritten */
	sceGeDrawSync(0);
	sceKernelSignalSema(g_sema_go, 1);
	ss_wait_jump(g_sema_done, h->ctx);
	return 0;		/* not reached */
}

/*
 * Called from the peek hook at the menu sites, after the real peek.
 * Must stay a real frame: ss_setjmp's context lives in it.
 */
void __attribute__((noinline)) ss_menu_peek(SceCtrlData *pad, int n)
{
	u32 b, want = PSP_CTRL_LTRIGGER;
	int i, r;

	if (n <= 0)
		return;
	ss_pick_input(pad, n);		/* the slot picker's left/right */
	b = pad[n - 1].Buttons;
	if ((b & want) && (b & (PSP_CTRL_SQUARE | PSP_CTRL_TRIANGLE))) {
		if (!g_latched) {
			g_latched = 1;
			if (b & PSP_CTRL_SQUARE) {
				sputs("== save\n");
				if (ss_setjmp(g_hdr.h.ctx) == 0) {
					ss_save();
				} else {
					/* back from a load: save-time frame */
					sputs("== resumed from load\n");
				}
				sflush();
			} else {
				sputs("== load\n");
				r = ss_load();
				shex("load_refused", r);
				sflush();
			}
		}
	} else if (!(b & (PSP_CTRL_SQUARE | PSP_CTRL_TRIANGLE))) {
		g_latched = 0;
	}
	/* hide L, SQUARE and TRIANGLE from POPS's menu */
	for (i = 0; i < n; i++)
		pad[i].Buttons &= ~(PSP_CTRL_LTRIGGER | PSP_CTRL_SQUARE |
				    PSP_CTRL_TRIANGLE);
}

u32 *ss_ctx(void) { return g_hdr.h.ctx; }
void ss_log(const char *s) { sputs(s); }
void ss_loghex(const char *n, u32 v) { shex(n, v); }
void ss_logflush(void) { sflush(); }

int ss_init(const char *dir)
{
	SceUID th;
	int n;

	for (n = 0; dir[n] && n < 255; n++)
		g_ssdir[n] = dir[n];
	g_ssdir[n] = 0;
	g_sema_go = sceKernelCreateSema("ssgo", 0, 0, 1, NULL);
	g_sema_done = sceKernelCreateSema("ssdone", 0, 0, 1, NULL);
	/* created now so its stack stays put between a save and a load */
	th = sceKernelCreateThread("sswork", ss_work, 0x10, 0x2000,
				   PSP_THREAD_ATTR_USER, NULL);
	if (th >= 0)
		sceKernelStartThread(th, 0, NULL);
	sputs("== ss_init v8 (4 slots)\n");
	shex("pops_text", g_pops_text);
	shex("sema_go", g_sema_go);
	shex("sema_done", g_sema_done);
	shex("sswork", th);
	sflush();
	return th;
}

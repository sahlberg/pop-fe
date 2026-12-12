/*
 * Savestate prototype 1 (launcher flag bit4, needs bit2 for the hooks).
 *
 * Runs inside the PS-button menu, on popsmain, from the controller-peek
 * hook: emulation is stopped there and the CD/memory card workers are idle.
 * Temporary controls while the menu is open: L+SQUARE saves, L+TRIANGLE
 * loads.  Both are hidden from POPS.
 *
 * Save: setjmp, then write SSTATE0.BIN = header (with the context) + user
 * memory + scratchpad + VRAM.  Load: check the header, hand the file to the
 * "sswork" thread and wait on a semaphore without touching the stack
 * (ss_wait_jump); sswork copies the image back, skipping every module but
 * POPS and every thread stack but popsmain's, flushes the caches, signals;
 * popsmain then longjmps into the save-time menu frame.  Same boot only.
 */
#include <pspkernel.h>
#include <pspctrl.h>
#include <psputils.h>
#include <pspge.h>
#include <pspthreadman.h>
#include "diag.h"

#define SS_MAGIC	0x30534650	/* "PFS0" */
#define SS_VERSION	1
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
};

int g_ss;			/* set by main.c from flag bit4 */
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
static char sbuf[2048];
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
	g_hdr.h.nreg = NREG;
	for (r = 0; r < NREG; r++) {
		g_hdr.h.reg[r][0] = g_reg[r].addr;
		g_hdr.h.reg[r][1] = g_reg[r].len;
	}
	path_of(path, "SSTATE0.BIN");
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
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

static void excl_build(void)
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

/* copy c bytes from the bounce buffer to dst, skipping excluded ranges */
static void put_chunk(u32 dst, u32 c, int use_excl)
{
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
		for (; a < stop; a += 4)
			*(volatile u32 *)a = g_bounce[(a - dst) / 4];
	}
}

static int ss_work(SceSize args, void *argp)
{
	for (;;) {
		u32 t0;
		int r, rd = 0;

		if (sceKernelWaitSema(g_sema_go, 1, NULL) < 0)
			break;
		t0 = sceKernelGetSystemTimeLow();
		for (r = 0; r < NREG && rd >= 0; r++) {
			u32 addr = g_reg[r].addr, len = g_reg[r].len;

			while (len) {
				u32 c = len > sizeof(g_bounce) ? sizeof(g_bounce) : len;

				rd = sceIoRead(g_fd, g_bounce, c);
				if (rd != (int)c) {
					rd = -1000 - r;
					break;
				}
				put_chunk(addr, c, r == 0);
				addr += c;
				len -= c;
			}
		}
		sceKernelDcacheWritebackInvalidateAll();
		sceKernelIcacheInvalidateAll();
		sceIoClose(g_fd);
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

	path_of(path, "SSTATE0.BIN");
	g_fd = sceIoOpen(path, PSP_O_RDONLY, 0777);
	if (g_fd < 0)
		return -1;
	size = sceIoLseek32(g_fd, 0, PSP_SEEK_END);
	sceIoLseek32(g_fd, 0, PSP_SEEK_SET);
	rh = sceIoRead(g_fd, &g_hdr, SS_HDR);
	for (r = 0; r < NREG; r++)
		want += g_reg[r].len;
	shex("load_size", size);
	shex("load_thid", h->thid);
	if (rh != SS_HDR || h->magic != SS_MAGIC || h->version != SS_VERSION ||
	    h->pops_text != g_pops_text || size != (int)want) {
		sceIoClose(g_fd);
		g_fd = -1;
		return -2;
	}
	if (h->thid != (u32)sceKernelGetThreadId()) {	/* other boot */
		sceIoClose(g_fd);
		g_fd = -1;
		return -3;
	}
	excl_build();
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
	sputs("== ss_init v1\n");
	shex("pops_text", g_pops_text);
	shex("sema_go", g_sema_go);
	shex("sema_done", g_sema_done);
	shex("sswork", th);
	sflush();
	return th;
}

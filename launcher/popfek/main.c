/*
 * POPFEK.PRX: kernel side of the pop-fe launcher.
 *
 * Loaded by our DATA.PSP before POPS.  It chains a start-module handler so it
 * sees POPS ("pops") after it is loaded and relocated but before it runs.
 *
 * CFW popcorn rewrites POPS's call to its own LZRC block decoder
 *     lw a2,12(s3)   0x8E66000C   <- pattern
 *     move a1,s0
 *     jal  <lzrc>                 <- pattern + 8, becomes jal <deflate trampoline>
 *     li   a0,0x9300
 * for unencrypted EBOOTs.  We read that word before popcorn's handler runs and,
 * with flag bit1, put it back afterwards.  Everything is logged to POPFEK.TXT
 * in the EBOOT folder.
 */
#include <pspkernel.h>
#include <pspsdk.h>
#include <psputilsforkernel.h>
#include <systemctrl.h>

PSP_MODULE_INFO("popfe_k", 0x1000, 1, 0);

#define PAT_LW   0x8E66000C
#define FLAG_LZRC 2

struct popfek_args {
	unsigned int flags;
	char dir[256];
};

static struct popfek_args g_args;
static STMOD_HANDLER g_prev;

/* filled in by the handler, written out by the log thread */
static volatile int g_nmods;
static char g_mods[16][28];
static volatile int g_pops_seen;
static u32 g_text_addr, g_text_size, g_npat, g_site;
static u32 g_before, g_after, g_final, g_restored;

static char logbuf[8192];
static int loglen;

static void lputs(const char *s)
{
	while (*s && loglen < (int)sizeof(logbuf) - 1)
		logbuf[loglen++] = *s++;
}

static void lhex(const char *name, u32 v)
{
	char b[10];
	int i;

	lputs(name);
	lputs("=0x");
	for (i = 0; i < 8; i++)
		b[i] = "0123456789abcdef"[(v >> (28 - 4 * i)) & 0xf];
	b[8] = '\n';
	b[9] = 0;
	lputs(b);
}

static int is_pops(const char *n)
{
	return n[0] == 'p' && n[1] == 'o' && n[2] == 'p' && n[3] == 's' && n[4] == 0;
}

static int handler(SceModule *mod)
{
	SceModule *m = mod;
	int pops = is_pops(m->modname);
	int ret = 0;

	if (g_nmods < 16) {
		int i;
		for (i = 0; i < 27 && m->modname[i]; i++)
			g_mods[g_nmods][i] = m->modname[i];
		g_mods[g_nmods][i] = 0;
	}
	g_nmods++;

	if (pops) {
		u32 a;

		g_pops_seen = 1;
		g_text_addr = m->text_addr;
		g_text_size = m->text_size;
		for (a = m->text_addr; a + 12 <= m->text_addr + m->text_size; a += 4) {
			if (_lw(a) == PAT_LW) {
				if (g_npat == 0)
					g_site = a + 8;
				g_npat++;
			}
		}
		if (g_npat)
			g_before = _lw(g_site);
	}

	if (g_prev)
		ret = g_prev(mod);

	if (pops && g_npat == 1) {
		g_after = _lw(g_site);
		/* only undo it if it was a jal into POPS's own text before */
		if ((g_args.flags & FLAG_LZRC) && (g_before >> 26) == 3 &&
		    g_after != g_before) {
			u32 t = (g_before & 0x03ffffff) << 2;
			t |= g_site & 0xf0000000;
			if (t >= g_text_addr && t < g_text_addr + g_text_size) {
				_sw(g_before, g_site);
				sceKernelDcacheWritebackInvalidateAll();
				sceKernelIcacheInvalidateAll();
				g_restored = 1;
			}
		}
		g_final = _lw(g_site);
	}
	/*
	 * POPS is done with: take the handler out again, so it is not called
	 * for the modules loaded while the game exits, after this module's
	 * code may be gone.  (The PS-button hangs first blamed on this were
	 * a CONFIG.BIN written by the savestate menu: see datapsp/menu.c.)
	 */
	if (pops)
		sctrlHENSetStartModuleHandler(g_prev);
	return ret;
}

static void write_log(int pass)
{
	char path[300];
	SceUID fd;
	int i, n;

	loglen = 0;
	lputs("popfek v4\n");
	lhex("pass", pass);
	lhex("flags", g_args.flags);
	lhex("prev_handler", (u32)g_prev);
	lhex("nmods", g_nmods);
	n = g_nmods < 16 ? g_nmods : 16;
	for (i = 0; i < n; i++) {
		lputs("mod=");
		lputs(g_mods[i]);
		lputs("\n");
	}
	lhex("pops_seen", g_pops_seen);
	lhex("text_addr", g_text_addr);
	lhex("text_size", g_text_size);
	lhex("npat", g_npat);
	lhex("site", g_site);
	lhex("site_off", g_site - g_text_addr);
	lhex("before", g_before);
	lhex("after", g_after);
	lhex("final", g_final);
	lhex("restored", g_restored);

	/* POPS's in-memory disc index (PSISOIMG+0x4000), 32 bytes per block */
	if (pass > 1) {
		static const u32 blocks[] = { 0, 1, 2, 3, 2782, 2783, 3190, 3191,
					      3192, 3193, 3199, 3200, 3201, 3204 };
		for (i = 0; i < (int)(sizeof(blocks) / sizeof(blocks[0])); i++) {
			u32 *e = (u32 *)(0x09e84000 + blocks[i] * 32);
			int k;
			lhex("blk", blocks[i]);
			for (k = 0; k < 8; k++)
				lhex(" w", e[k]);
		}
	}

	for (n = 0; g_args.dir[n]; n++)
		path[n] = g_args.dir[n];
	path[n] = 0;
	{
		const char *f = "POPFEK0.TXT";
		while ((path[n++] = *f++))
			;
		path[n - 6] = '0' + pass;
	}
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
	if (fd >= 0) {
		sceIoWrite(fd, logbuf, loglen);
		sceIoClose(fd);
	}
}

static int log_thread(SceSize args, void *argp)
{
	int i;

	/*
	 * Pass 1 as soon as POPS has started (in case it then locks up the
	 * PSP), pass 2 ten seconds later when it is reading the disc image.
	 */
	for (i = 0; i < 3000 && !g_pops_seen; i++)
		sceKernelDelayThread(10 * 1000);
	sceKernelDelayThread(50 * 1000);
	write_log(1);
	/* passes 2..5 at about 1, 3, 6 and 10 s: the index once loaded */
	sceKernelDelayThread(1000 * 1000);
	write_log(2);
	sceKernelDelayThread(2000 * 1000);
	write_log(3);
	sceKernelDelayThread(3000 * 1000);
	write_log(4);
	sceKernelDelayThread(4000 * 1000);
	write_log(5);
	return sceKernelExitDeleteThread(0);
}

int module_start(SceSize args, void *argp)
{
	SceUID th;
	char *s = argp, *d = (char *)&g_args;
	SceSize i;

	for (i = 0; i < args && i < sizeof(g_args); i++)
		d[i] = s[i];
	g_args.dir[sizeof(g_args.dir) - 1] = 0;

	g_prev = sctrlHENSetStartModuleHandler(handler);

	th = sceKernelCreateThread("popfek_log", log_thread, 0x30, 0x1000, 0, NULL);
	if (th >= 0)
		sceKernelStartThread(th, 0, NULL);
	return 0;
}

int module_stop(SceSize args, void *argp)
{
	if (!g_pops_seen)
		sctrlHENSetStartModuleHandler(g_prev);
	return 0;
}

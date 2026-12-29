/*
 * pop-fe DATA.PSP launcher.
 *
 * Does what Dark_AleX's "complex" launcher does (ask popsman to load POPS for
 * this EBOOT), then patches POPS in memory, in user mode.  Everything it does
 * is logged to LAUNCH.TXT in the EBOOT's folder.  README.md lists the base
 * features every build must keep.
 *
 * pop-fe patches popfe_cfg[1] in the built DATA.PSP to select features:
 *   bit0  OBSOLETE: load POPFEK.PRX (ARK-only kernel helper).  With bit1
 *         it does the decoder fix instead of lzrcfix.c.  Do not use.
 *   bit1  put POPS's own LZRC block decoder back (lzrcfix.c, user mode).
 *         BASE FEATURE: see README.md; any change here must keep it working.
 *   bit2  savestate diagnostics (diag.c): count POPS display/ctrl calls
 *   bit3  with bit2: dump POPS's image at start, and user memory, VRAM and
 *         scratchpad 3 s into the first PS-button menu
 *   bit4  with bit2: savestates in the PS-button menu (savestate.c, menu.c);
 *         off by itself on a POPS build the menu patch does not know
 *   bit5  let POPS read raw 0x9300 blocks (rawfix.c).  BASE FEATURE: see
 *         README.md; any change here must keep it working.
 *   bit6  with bit5: log raw_calls to LAUNCH.TXT every 30 s for 5 minutes
 */
#include <pspkernel.h>
#include <pspiofilemgr.h>
#include <kubridge.h>
#include "diag.h"

PSP_MODULE_INFO("complex", 0, 1, 0);

/* No libc: these are all we need */
static int strlen(const char *s) { int n = 0; while (s[n]) n++; return n; }
static char *strcpy(char *d, const char *s) { char *r = d; while ((*d++ = *s++)); return r; }
static char *strcat(char *d, const char *s) { strcpy(d + strlen(d), s); return d; }
static char *strrchr(const char *s, int c)
{
	const char *r = 0;
	for (; *s; s++)
		if (*s == c)
			r = s;
	return (char *)r;
}
static void strncpy0(char *d, const char *s, int n)
{
	while (n-- > 0 && (*d = *s)) d++, s++;
	*d = 0;
}

int scePopsManLoadModule(const char *path, int flags);
void scePopsManExitVSHKernel(int error);

/* 'PFLC', flags, reserved, reserved.  Found and patched by pop-fe. */
volatile unsigned int popfe_cfg[4] = { 0x434C4650, 0x1, 0, 0 };

struct popfek_args {
	unsigned int flags;
	char dir[256];
};

static char logbuf[4096];
static int loglen;

void lputs(const char *s)
{
	while (*s && loglen < (int)sizeof(logbuf) - 1)
		logbuf[loglen++] = *s++;
}

void lhex(const char *name, unsigned int v)
{
	char b[12];
	int i;

	lputs(name);
	lputs("=0x");
	for (i = 0; i < 8; i++)
		b[i] = "0123456789abcdef"[(v >> (28 - 4 * i)) & 0xf];
	b[8] = '\n';
	b[9] = 0;
	lputs(b);
}

static const char *g_dir;

static void lflush(const char *dir)
{
	char path[300];
	SceUID fd;

	strcpy(path, dir);
	strcat(path, "LAUNCH.TXT");
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
	if (fd >= 0) {
		sceIoWrite(fd, logbuf, loglen);
		sceIoClose(fd);
	}
}

void lflush_now(void)
{
	if (g_dir)
		lflush(g_dir);
}

static int user_main(int argc, char **argv)
{
	static struct popfek_args ka;
	char path[300];
	char *slash;
	unsigned int flags = popfe_cfg[1];
	int popfek_ok = 0;
	int menu_ret = 0;
	int ret;

	/* EBOOT folder, with the trailing slash */
	strncpy0(ka.dir, argc > 0 ? argv[0] : "", sizeof(ka.dir) - 1);
	slash = strrchr(ka.dir, '/');
	if (slash)
		slash[1] = 0;

	lputs("pop-fe launcher v28\n");
	lputs("argv0=");
	lputs(argc > 0 ? argv[0] : "(none)");
	lputs("\n");
	lhex("argc", argc);
	lhex("flags", flags);

	if (flags & 1) {
		SceUID uid;
		int status = 0;

		strcpy(path, ka.dir);
		strcat(path, "POPFEK.PRX");
		ka.flags = flags;
		uid = kuKernelLoadModule(path, 0, NULL);
		lhex("popfek_load", uid);
		if (uid >= 0) {
			ret = sceKernelStartModule(uid, sizeof(ka), &ka, &status, NULL);
			lhex("popfek_start", ret);
			lhex("popfek_status", status);
			popfek_ok = ret >= 0;
		}
	}

	/*
	 * An LZRC EBOOT needs POPFEK to put POPS's own decoder back; without
	 * it popcorn's deflate path hard-locks the PSP.  Exit instead.
	 */
	if ((flags & 3) == 3 && !popfek_ok) {
		lputs("LZRC needs POPFEK, which did not start: exiting\n");
		lflush(ka.dir);
		scePopsManExitVSHKernel(0x80000004);
		sceKernelExitDeleteThread(0);
	}

	/* Written before POPS starts, so a hang later still leaves the log */
	lflush(ka.dir);

	/*
	 * Savestates patch POPS's menu init, which popsmain (prio 0x20) runs
	 * soon after it starts: outrank it so nothing of POPS runs between
	 * LoadModule returning and the patch, and do no I/O before it.
	 */
	if (flags & (2 | 16 | 32))
		sceKernelChangeThreadPriority(0, 0x10);
	ret = scePopsManLoadModule(argc > 0 ? argv[0] : "", 1);
	if (ret < 0)
		scePopsManExitVSHKernel(0x80000004);
	/*
	 * BASE FEATURES (lzrcfix.c, rawfix.c, README.md): POPS must not run
	 * between LoadModule returning and these, so no I/O before them and
	 * keep the raised priority until they are done.  Do not move or
	 * reorder this.
	 */
	{
		int lz = 0, raw = 0;

		if ((flags & 3) == 2)
			lz = lzrc_install();
		if (flags & 32)
			raw = raw_install();
		if (!(flags & 16))
			sceKernelChangeThreadPriority(0, 0x20);
		if ((flags & 3) == 2) {
			lhex("lzrc_install", lz);
			/*
			 * An LZRC EBOOT with popcorn's deflate call left in
			 * hard-locks the PSP: go back to the XMB instead.
			 */
			if (lz < 0) {
				if (lz == -1)	/* POPS not found: say what was loaded */
					pops_find_log();
				lputs("LZRC decoder not restored: exiting\n");
				lflush(ka.dir);
				scePopsManExitVSHKernel(0x80000004);
				sceKernelExitDeleteThread(0);
			}
		}
		if (flags & 32) {
			lhex("raw_install", raw);
			lhex("raw_mode", raw_mode());
			if (raw == -1 && (flags & 3) != 2)
				pops_find_log();
		}
		if (flags & (2 | 32))
			lflush(ka.dir);
	}
	if (flags & 16) {
		u32 t = ss_find_pops();

		menu_ret = t ? ss_menu_install(t) : -100;
		sceKernelChangeThreadPriority(0, 0x20);
		/*
		 * The menu patch knows one POPS build and checks every word it
		 * changes.  On any other POPS it changes nothing: then run the
		 * game exactly as without savestates, no hooks at all.
		 */
		if (menu_ret < 0) {
			lhex("savestates off, menu_install", menu_ret);
			flags &= ~(4 | 8 | 16);
			lflush(ka.dir);
		}
	}

	if (flags & 4) {
		g_dir = ka.dir;
		g_dump = (flags & 8) != 0;
		g_ss = (flags & 16) != 0;
		lhex("popsman_ret", ret);
		lhex("menu_install", menu_ret);
		lhex("diag_ret", diag_install(ka.dir));
		lflush(ka.dir);
	}

	/* how many raw blocks POPS has read through raw_read (bit6: log it) */
	if ((flags & 32) && (flags & 64)) {
		int i;

		for (i = 1; i <= 10; i++) {
			sceKernelDelayThread(30 * 1000 * 1000);
			lhex("t_30s", i);
			lhex("raw_calls", raw_calls());
			lflush(ka.dir);
		}
	}

	sceKernelExitDeleteThread(0);
	return 0;
}

/*
 * The loader passes the EBOOT path as the argument block (argv[0]).
 * Like Dark_AleX's launcher (pspsdk crt0), run in a user_main thread.
 */
static int main_thread(SceSize args, void *argp)
{
	char *argv[1] = { (char *)argp };

	return user_main(args ? 1 : 0, argv);
}

int module_start(SceSize args, void *argp)
{
	SceUID th;

	th = sceKernelCreateThread("user_main", main_thread, 0x20, 0x4000,
				   PSP_THREAD_ATTR_USER, NULL);
	if (th >= 0)
		sceKernelStartThread(th, args, argp);
	return 0;
}

/*
 * Finds POPS among the loaded modules.  Every patch (lzrcfix, rawfix, the
 * savestate menu, diag) looks POPS up through here.
 *
 * The list holds NMOD ids: with many CFW plugins loaded more than 64 modules
 * are possible, and POPS, loaded last, would then fall off the end of a short
 * list.  When POPS is not found, pops_find_log() writes what was seen to
 * LAUNCH.TXT (pop-fe issue #319: lzrc_install=-1 with nothing else to go on).
 */
#include <pspkernel.h>
#include "diag.h"

#define NMOD 256

static SceUID g_mods[NMOD];
static int g_list_ret;		/* sceKernelGetModuleIdList's return */
static int g_nmod;		/* module count it reported */

static int streq(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

/* 0 and *mi filled in if POPS is loaded, -1 if not */
int pops_find(SceKernelModuleInfo *mi)
{
	int i;

	g_nmod = 0;
	g_list_ret = sceKernelGetModuleIdList(g_mods, sizeof(g_mods), &g_nmod);
	if (g_list_ret < 0)
		return -1;
	for (i = 0; i < g_nmod && i < NMOD; i++) {
		mi->size = sizeof(*mi);
		if (sceKernelQueryModuleInfo(g_mods[i], mi) >= 0 &&
		    streq(mi->name, "pops"))
			return 0;
	}
	return -1;
}

/*
 * After a failed pops_find(): the list call's result, the module count, and
 * every module's name ("?" plus the error for one user mode cannot query,
 * such as a kernel module).  Only buffers text: no I/O.
 */
void pops_find_log(void)
{
	SceKernelModuleInfo mi;
	int i, r;

	lhex("modlist_ret", g_list_ret);
	lhex("modlist_n", g_nmod);
	if (g_list_ret < 0)
		return;
	for (i = 0; i < g_nmod && i < NMOD; i++) {
		mi.size = sizeof(mi);
		r = sceKernelQueryModuleInfo(g_mods[i], &mi);
		if (r >= 0) {
			mi.name[sizeof(mi.name) - 1] = 0;
			lputs("mod ");
			lputs(mi.name);
			lputs("\n");
		} else {
			lhex("mod ? err", r);
		}
	}
}

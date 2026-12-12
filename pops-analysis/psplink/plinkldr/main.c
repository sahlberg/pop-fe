/*
 * plinkldr.prx -- start psplink inside a POPS game (debugger phase 0).
 *
 * Loaded by ARK as a "pops" plugin.  POPS does not load the USB bus
 * driver, and psplink imports it, so psplink cannot be a plugin itself:
 * this one loads flash0:/kd/usb.prx first, then psplink.prx from the
 * same folder as this module, passing psplink its own path so it finds
 * psplink.ini and usbhostfs.prx there.  Steps go to plinkldr.txt in that
 * folder, so a failure is visible without USB.
 *
 * psplink must be the pops branch build (PSPLINK_POPS): stock psplink
 * hooks sceKernelExitGame, and Quit in the PS menu would hang.
 */
#include <pspsdk.h>
#include <pspkernel.h>
#include <psploadcore.h>
#include <pspmodulemgr.h>
#include <pspiofilemgr.h>
#include <pspthreadman.h>
#include <string.h>

PSP_MODULE_INFO("plinkldr", 0x1007, 1, 0);

static char g_dir[256], g_log[2048];
static int g_len;

static void lput(const char *s)
{
	while (*s && g_len < (int)sizeof(g_log) - 1)
		g_log[g_len++] = *s++;
}

static void lhex(const char *n, u32 v)
{
	char t[12];
	int i;

	lput(n);
	lput("=");
	for (i = 0; i < 8; i++)
		t[i] = "0123456789abcdef"[(v >> (28 - 4 * i)) & 15];
	t[8] = '\n';
	t[9] = 0;
	lput(t);
}

static void lflush(void)
{
	char p[300];
	SceUID fd;

	strcpy(p, g_dir);
	strcat(p, "plinkldr.txt");
	fd = sceIoOpen(p, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
	if (fd >= 0) {
		sceIoWrite(fd, g_log, g_len);
		sceIoClose(fd);
	}
}

static int load_start(const char *path, int args, void *argp)
{
	SceUID id = sceKernelLoadModule(path, 0, NULL);
	int st;

	if (id < 0)
		return id;
	return sceKernelStartModule(id, args, argp, &st, NULL);
}

static int ldr_thread(SceSize args, void *argp)
{
	char p[300];

	lput("plinkldr v1\n");
	lput("dir=");
	lput(g_dir);
	lput("\n");
	if (!sceKernelFindModuleByName("sceUSB_Driver"))
		lhex("usb.prx", load_start("flash0:/kd/usb.prx", 0, NULL));
	else
		lput("usb.prx already loaded\n");
	strcpy(p, g_dir);
	strcat(p, "psplink.prx");
	lhex("psplink.prx", load_start(p, strlen(p) + 1, p));
	lflush();
	return sceKernelExitDeleteThread(0);
}

int module_start(SceSize args, void *argp)
{
	char *slash;
	SceUID th;

	if (args > 0 && args < sizeof(g_dir)) {
		memcpy(g_dir, argp, args);
		g_dir[args - 1] = 0;
	} else {
		strcpy(g_dir, "ms0:/seplugins/psplink/x");
	}
	slash = strrchr(g_dir, '/');
	if (slash)
		slash[1] = 0;
	th = sceKernelCreateThread("plinkldr", ldr_thread, 0x20, 0x2000, 0, NULL);
	if (th >= 0)
		sceKernelStartThread(th, 0, NULL);
	return 0;
}

int module_stop(SceSize args, void *argp)
{
	return 0;
}

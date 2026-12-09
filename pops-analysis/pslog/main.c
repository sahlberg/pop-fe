/*
 * pslog.prx -- viability test for USB telemetry out of a running POPS game.
 *
 * Loaded by ARK as a "pops" plugin.  One low-priority kernel thread:
 *   1. makes sure the USB bus driver is loaded, loads usbhostfs.prx,
 *      starts the bus + hostfs USB drivers and activates PID 0x1C9;
 *   2. opens host0:/pslog.txt on the PC (usbhostfs_pc serves host0:);
 *   3. once a second writes a heartbeat line: seq, ms since start,
 *      PSP vcount, a sampled checksum of PS1 RAM, the PS1 exception
 *      vector words, and how long the previous write took;
 *   4. at 15 s and 45 s dumps all 2 MB of PS1 RAM to host0:/ram15.bin
 *      and host0:/ram60.bin (v2: plus a full PSP RAM reference dump at 30 s);
 *   5. every 20 ms drains the guest's log ring (found by scanning PS1 RAM
 *      for its 'PSLG' header, see tools/mkppf_pslog.py) to
 *      host0:/ps1log.bin as raw 16-byte records; pslog_decode.py decodes them.
 *
 * Every setup step is also appended to ms0:/seplugins/pslog_status.txt,
 * so a failure is diagnosable without USB.
 *
 * PS1 RAM: POPS maps guest RAM at PSP 0x09800000 ((addr & 0x1FFFFF) |
 * 0x09800000, see pops-analysis/README.md); the same ins idiom is in every
 * pops_0Ng.prx.  Reads go through the cached view so they see what POPS
 * last wrote.
 */
#include <pspsdk.h>
#include <pspkernel.h>
#include <pspdisplay.h>
#include <psploadcore.h>
#include <pspmodulemgr.h>
#include <pspiofilemgr.h>
#include <pspthreadman.h>
#include <pspthreadman_kernel.h>
#include <pspsysmem_kernel.h>
#include <pspintrman.h>
#include <pspctrl.h>
#include <systemctrl.h>
#include <string.h>

PSP_MODULE_INFO("pslog", 0x1007, 1, 0);

#define PS1RAM_BASE   0x09800000
#define PS1RAM_SIZE   0x00200000
#define STATUS_PATH   "ms0:/seplugins/pslog_status.txt"
#define HOSTFS_PRX    "ms0:/seplugins/usbhostfs.prx"
#define USBBUS_NAME   "USBBusDriver"
#define HOSTFS_NAME   "USBHostFSDriver"
#define HOSTFS_PID    0x1C9

#define NID_sceUsbStart     0xAE5DE6AF
#define NID_sceUsbActivate  0x586DB82C
#define NID_sceUsbGetState  0xC21645A4
#define NID_sceCtrlPeekBufferPositive 0x3A622550

typedef int (*usbstart_fn)(const char *, int, void *);
typedef int (*usbactivate_fn)(u32);
typedef int (*usbgetstate_fn)(void);

static char *put_str(char *p, const char *s)
{
	while (*s)
		*p++ = *s++;
	return p;
}

static char *put_hex(char *p, u32 v)
{
	int i;
	for (i = 7; i >= 0; i--) {
		int n = (v >> (i * 4)) & 15;
		*p++ = n < 10 ? '0' + n : 'a' + n - 10;
	}
	return p;
}

static char *put_dec(char *p, u32 v)
{
	char t[12];
	int n = 0;
	do {
		t[n++] = '0' + v % 10;
		v /= 10;
	} while (v);
	while (n)
		*p++ = t[--n];
	return p;
}

/* v6: set while POPS is suspended for a trigger dump.  POPS streams the
 * disc image from ms0, so a thread frozen mid-read may hold the FAT lock:
 * touching ms0 then would block forever with POPS frozen. */
static volatile int g_no_ms0;

static void status(const char *msg, u32 val)
{
	char line[128], *p = line;
	SceUID fd;

	if (g_no_ms0)
		return;

	p = put_str(p, msg);
	p = put_str(p, " 0x");
	p = put_hex(p, val);
	*p++ = '\n';
	fd = sceIoOpen(STATUS_PATH, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_APPEND, 0777);
	if (fd >= 0) {
		sceIoWrite(fd, line, p - line);
		sceIoClose(fd);
	}
}

static int load_start(const char *path)
{
	int st;
	SceUID m = sceKernelLoadModule(path, 0, NULL);
	if (m < 0)
		return m;
	return sceKernelStartModule(m, 0, NULL, &st, NULL);
}

static u32 now_us(void)
{
	return sceKernelGetSystemTimeLow();
}

static void dump_ram(SceUID log, const char *path)
{
	char line[128], *p = line;
	u32 t = now_us(), off;
	int total = 0, r;
	SceUID fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0644);

	if (fd >= 0) {
		for (off = 0; off < PS1RAM_SIZE; off += 0x10000) {
			r = sceIoWrite(fd, (void *)(PS1RAM_BASE + off), 0x10000);
			if (r < 0)
				break;
			total += r;
		}
		sceIoClose(fd);
	}
	t = now_us() - t;
	p = put_str(p, "dump ");
	p = put_str(p, path);
	p = put_str(p, " fd=");
	p = put_hex(p, fd);
	p = put_str(p, " bytes=");
	p = put_dec(p, total);
	p = put_str(p, " us=");
	p = put_dec(p, t);
	p = put_str(p, " KBps=");
	p = put_dec(p, t >= 1000 ? ((u32)total / 1024) * 1000 / (t / 1000) : 0);
	*p++ = '\n';
	sceIoWrite(log, line, p - line);
}

/*
 * Guest log ring, written by the PS1 game (tools/mkppf_pslog.py):
 *   w[0] 'PSLG'  w[1] head (records ever written)  w[2] size  w[3] version
 *   then size records of 4 words: tag<<24|seq, frame, a, b.
 */
#define RING_MAGIC 0x474C5350

static volatile u32 *g_ring;
static u32 g_tail;

static volatile u32 *find_ring(void)
{
	volatile u32 *ram = (volatile u32 *)PS1RAM_BASE;
	u32 i, size;

	for (i = 0; i < PS1RAM_SIZE / 4 - 4; i++) {	/* v5b: any word alignment (MKT ring is at 0x99628) */
		if (ram[i] != RING_MAGIC || ram[i + 3] != 1)
			continue;
		size = ram[i + 2];
		if (size == 0 || size > 4096 || (size & (size - 1)))
			continue;
		if (i + 4 + size * 4 > PS1RAM_SIZE / 4)
			continue;
		if (ram[i + 1] == 0)
			continue;	/* v5: a live ring has published records */
		return ram + i;
	}
	return NULL;
}

/*
 * Raw drain: write the new records straight out of PS1 RAM, at most two
 * writes when the ring wraps.  No formatting on the PSP; the PC decoder
 * (pslog_decode.py) checks each record's seq for overruns and torn slots.
 */
static void drain_ring(SceUID fd)
{
	u32 head, size, first, n;

	if (!g_ring || fd < 0)
		return;
	head = g_ring[1];
	size = g_ring[2];
	if (head == g_tail)
		return;
	if (head - g_tail > size)
		g_tail = head - size;	/* overrun: the decoder sees the seq gap */
	{
		static u32 batch;
		u32 ts[4];
		ts[0] = 0xFE000000 | (batch++ & 0xFFFFFF);
		ts[1] = now_us();
		ts[2] = head;
		ts[3] = sceDisplayGetVcount();
		sceIoWrite(fd, ts, sizeof(ts));
	}
	while (g_tail != head) {
		first = g_tail & (size - 1);
		n = head - g_tail;
		if (n > size - first)
			n = size - first;
		sceIoWrite(fd, (void *)(g_ring + 4 + first * 4), n * 16);
		g_tail += n;
	}
}


/*
 * ---------------------------------------------------------------------
 * Hang watchdog (v2).
 *
 * A high-priority, mostly-sleeping thread.  Every 250 ms it takes a sparse
 * signature of PS1 RAM.  A running PS1 game changes RAM every frame (stack,
 * pad buffers, ordering tables), so once the signature has been still for
 * WD_STILL_US after the arm time, the guest is declared dead and the
 * watchdog, once:
 *   1. snapshots every PSP thread (A), waits 1 s, snapshots again (B) --
 *      status, wait type/object, run clocks and the raw kernel debug
 *      status, so the PC can tell "POPS spinning" (run clocks rising)
 *      from "POPS blocked" (waiting, and on what) from "POPS gone";
 *   2. suspends every user thread (POPS) so the dumps are consistent and
 *      a spinning POPS thread cannot starve the USB I/O, snapshots (C);
 *   3. writes the report to host0:/hang.txt -- v8: ONLY host0, and no
 *      ms0 status lines either from the moment of the hang: a suspended
 *      POPS can leave the stick locked and block the dumps forever;
 *   4. dumps PS1 RAM, PSP VRAM, scratchpad and all PSP RAM to host0:.
 * The HOME menu pauses the guest too; while a system dialog thread
 * (SceDialog*, ScePafJob) exists the watchdog treats the stillness as
 * deliberate, and system (Sce*) threads are never suspended.  (v6 and
 * earlier froze the HOME menu: opening it for 4 s fired the watchdog, which
 * suspended the dialog threads for good -- the PSP had to be power-cycled.)
 * ---------------------------------------------------------------------
 */
#define WD_PRIO       0x0A
#define WD_PERIOD_US  250000
#define WD_STILL_US   4000000
#define WD_ARM_US     25000000
#define MAXTH         96

static SceUID g_wd_thid = -1, g_log_thid = -1;
static volatile int g_hang;

static char g_hbuf[48 * 1024];
static int g_hlen;

static void hput(const char *s)
{
	while (*s && g_hlen < (int)sizeof(g_hbuf) - 1)
		g_hbuf[g_hlen++] = *s++;
}

static void hhex(u32 v)
{
	char t[9];
	put_hex(t, v);
	t[8] = 0;
	hput(t);
}

static void hdec(u32 v)
{
	char t[12], *e = put_dec(t, v);
	*e = 0;
	hput(t);
}

static u32 ram_sig(void)
{
	volatile u32 *ram = (volatile u32 *)PS1RAM_BASE;
	u32 i, sum = 0;
	for (i = 0; i < PS1RAM_SIZE / 4; i += 16)
		sum = sum * 31 + ram[i];
	return sum;
}


/*
 * ---------------------------------------------------------------------
 * v4: on-screen liveness beacon, independent of threads, USB and ms0.
 *
 * A kernel alarm (timer INTERRUPT context) fires every 100 ms and paints
 * a 32x32 square at the top-left of the displayed PSP framebuffer, toggling
 * every 500 ms (1 Hz blink).  While POPS runs it repaints every frame, so
 * the square only shows once the screen freezes.  Colour = what is alive:
 *   GREEN  blink  interrupts alive, watchdog thread alive, no hang seen yet
 *   BLUE   blink  watchdog detected the hang and is writing the report
 *   WHITE  blink  watchdog finished all the dumps
 *   YELLOW blink  L-trigger dump in progress (POPS frozen; resumes after)
 *   RED    blink  interrupts alive, but the watchdog thread (prio 0x0A)
 *                 has not run for >1 s: threads are starved/dead
 *   no square, or a square that stops blinking: interrupts are dead
 * The framebuffer address is cached by the watchdog every 250 ms (the
 * alarm reads only memory and VRAM).
 * ---------------------------------------------------------------------
 */
static volatile u32 g_fb_addr, g_fb_width, g_fb_fmt;
/* v6 L-trigger dump: 1 = POPS frozen, VRAM not yet captured (beacon stays
 * off the framebuffer); 2 = VRAM captured, rest dumping (YELLOW) */
static volatile int g_trig_phase;
static volatile u32 g_wd_beat;		/* watchdog loop counter */
static volatile u32 g_alarm_ticks;
static volatile int g_dumps_done;

static void fb_cache(void)
{
	void *top = NULL;
	int w = 0, fmt = 0;
	if (sceDisplayGetFrameBuf(&top, &w, &fmt, 0) == 0 && top && w > 0) {
		g_fb_addr = (u32)top;
		g_fb_width = w;
		g_fb_fmt = fmt;
	}
}

static SceUInt beacon_alarm(void *common)
{
	static u32 last_beat, beat_tick;
	u32 tick = ++g_alarm_ticks, x, y, c32, addr = g_fb_addr;
	u16 c16;
	int on = (tick / 5) & 1;

	if (g_wd_beat != last_beat) {
		last_beat = g_wd_beat;
		beat_tick = tick;
	}
	if (!addr || g_trig_phase == 1)
		return 100000;
	if (g_trig_phase == 2)
		c32 = 0x0000FFFF;		/* yellow: L-trigger dump running */
	else if (g_dumps_done)
		c32 = 0x00FFFFFF;		/* white */
	else if (g_hang)
		c32 = 0x00FF0000;		/* blue (ABGR) */
	else if (tick - beat_tick > 10)
		c32 = 0x000000FF;		/* red */
	else
		c32 = 0x0000FF00;		/* green */
	if (!on)
		c32 = 0;
	/* 5650 / 5551 / 4444 approximations for the 16-bit formats */
	if (g_fb_fmt == 0)
		c16 = ((c32 >> 3) & 0x1F) | (((c32 >> 10) & 0x3F) << 5) | (((c32 >> 19) & 0x1F) << 11);
	else if (g_fb_fmt == 1)
		c16 = ((c32 >> 3) & 0x1F) | (((c32 >> 11) & 0x1F) << 5) | (((c32 >> 19) & 0x1F) << 10) | 0x8000;
	else
		c16 = ((c32 >> 4) & 0xF) | (((c32 >> 12) & 0xF) << 4) | (((c32 >> 20) & 0xF) << 8) | 0xF000;
	addr = (addr & 0x1FFFFFFF) | 0x40000000;	/* uncached */
	for (y = 8; y < 40; y++) {
		if (g_fb_fmt == 3) {
			volatile u32 *row = (volatile u32 *)addr + y * g_fb_width;
			for (x = 8; x < 40; x++)
				row[x] = c32 | 0xFF000000;
		} else {
			volatile u16 *row = (volatile u16 *)addr + y * g_fb_width;
			for (x = 8; x < 40; x++)
				row[x] = c16;
		}
	}
	return 100000;
}

static void snap_waitobj(int wt, SceUID id)
{
	if (wt == 3) {				/* semaphore */
		SceKernelSemaInfo si;
		memset(&si, 0, sizeof(si));
		si.size = sizeof(si);
		if (sceKernelReferSemaStatus(id, &si) == 0) {
			hput("    sema '"); hput(si.name); hput("' attr="); hhex(si.attr);
			hput(" init="); hdec(si.initCount); hput(" cur="); hdec(si.currentCount);
			hput(" max="); hdec(si.maxCount); hput(" nwait="); hdec(si.numWaitThreads);
			hput("\n");
		}
	} else if (wt == 4) {			/* event flag */
		SceKernelEventFlagInfo ei;
		memset(&ei, 0, sizeof(ei));
		ei.size = sizeof(ei);
		if (sceKernelReferEventFlagStatus(id, &ei) == 0) {
			hput("    evf '"); hput(ei.name); hput("' attr="); hhex(ei.attr);
			hput(" init="); hhex(ei.initPattern); hput(" cur="); hhex(ei.currentPattern);
			hput(" nwait="); hdec(ei.numWaitThreads);
			hput("\n");
		}
	}
}

/* sizes to try for the kernel debug status; the 6.60 layout is unverified */
static const u32 kinfo_sizes[] = { 0x90, 0x8C, 0x94, 0x98, 0xA0, 0x88, 0x84, 0x80 };

static void snapshot(char tag)
{
	static SceUID ids[MAXTH];
	int count = 0, i, j, rc;
	u32 kinfo[64];

	rc = sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids, MAXTH, &count);
	hput("== snapshot "); { char t[2] = { tag, 0 }; hput(t); }
	hput(" t_us="); hdec(now_us()); hput(" idlist rc="); hhex(rc);
	hput(" count="); hdec(count); hput("\n");
	if (count > MAXTH)
		count = MAXTH;
	for (i = 0; i < count; i++) {
		SceKernelThreadInfo ti;
		memset(&ti, 0, sizeof(ti));
		ti.size = sizeof(ti);
		rc = sceKernelReferThreadStatus(ids[i], &ti);
		hput("T"); { char t[2] = { tag, 0 }; hput(t); }
		hput(" uid="); hhex(ids[i]); hput(" rc="); hhex(rc);
		hput(" name='"); hput(ti.name); hput("' attr="); hhex(ti.attr);
		hput(" st="); hdec(ti.status); hput(" pri="); hdec(ti.currentPriority);
		hput("/"); hdec(ti.initPriority); hput(" wt="); hdec(ti.waitType);
		hput(" wid="); hhex(ti.waitId); hput(" wake="); hdec(ti.wakeupCount);
		hput(" exit="); hhex(ti.exitStatus);
		hput(" clk="); hhex(ti.runClocks.hi); hhex(ti.runClocks.low);
		hput(" ipre="); hdec(ti.intrPreemptCount); hput(" tpre="); hdec(ti.threadPreemptCount);
		hput(" rel="); hdec(ti.releaseCount); hput(" entry="); hhex((u32)ti.entry);
		hput(" stack="); hhex((u32)ti.stack); hput("+"); hhex(ti.stackSize);
		hput(" gp="); hhex((u32)ti.gpReg); hput("\n");
		if (ti.status & PSP_THREAD_WAITING)
			snap_waitobj(ti.waitType, ti.waitId);

		/* raw kernel debug status: decoded offline (thContext/EPC) */
		for (j = 0; j < (int)(sizeof(kinfo_sizes) / sizeof(kinfo_sizes[0])); j++) {
			int intc;
			memset(kinfo, 0, sizeof(kinfo));
			kinfo[0] = kinfo_sizes[j];
			intc = sceKernelCpuSuspendIntr();
			rc = sceKernelReferThreadDebugStatus(ids[i], (SceKernelThreadKInfo *)kinfo);
			sceKernelCpuResumeIntr(intc);
			if (rc == 0)
				break;
		}
		hput("  K size="); hhex(kinfo_sizes[j < (int)(sizeof(kinfo_sizes) / sizeof(kinfo_sizes[0])) ? j : 0]);
		hput(" rc="); hhex(rc); hput(" w=");
		for (j = 0; j < 40; j++) {
			hhex(kinfo[j]);
			hput(j < 39 ? "," : "\n");
		}
		if (rc == 0) {
			/* any kernel pointer past the fixed fields: thContext,
			 * vfpu, scContext.  Copy 0x120 bytes under intr lock. */
			for (j = 28; j < 40; j++) {
				u32 p = kinfo[j], w[72];
				int k, intc;
				if (p < 0x88000000 || p >= 0x88400000 || (p & 3))
					continue;
				intc = sceKernelCpuSuspendIntr();
				for (k = 0; k < 72; k++)
					w[k] = ((volatile u32 *)p)[k];
				sceKernelCpuResumeIntr(intc);
				hput("  P"); hdec(j); hput("@"); hhex(p); hput("=");
				for (k = 0; k < 72; k++) {
					hhex(w[k]);
					hput(k < 71 ? "," : "\n");
				}
			}
		}
	}
}

static void log_modules(void)
{
	static const char *names[] = { "pops", "scePops_Manager", "popsman", "pslog", "USBHostFS", NULL };
	int i;
	hput("model="); hdec(sceKernelGetModel()); hput("\n");
	for (i = 0; names[i]; i++) {
		SceModule *m = sceKernelFindModuleByName(names[i]);
		hput("module '"); hput(names[i]); hput("' ");
		if (!m) {
			hput("not found\n");
			continue;
		}
		hput("text="); hhex(m->text_addr); hput("+"); hhex(m->text_size);
		hput(" data="); hhex(m->data_size); hput(" bss="); hhex(m->bss_size);
		hput(" gp="); hhex(m->gp_value); hput(" ent="); hhex(m->entry_addr);
		hput("\n");
	}
}

static int write_file(const char *path, const void *buf, int len)
{
	SceUID fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0644);
	int r;
	if (fd < 0)
		return fd;
	r = sceIoWrite(fd, buf, len);
	sceIoClose(fd);
	return r;
}

/*
 * v3: copy every chunk through a static bounce buffer, so the USB driver
 * never touches the dumped address itself, and log each region to ms0
 * BEFORE starting it, so a crash names the region that caused it.
 * v2 died at 0x88400000 (the volatile partition POPS locks): exactly
 * 4 MB of a 0x88000000 dump arrived, then the whole PSP stopped.
 * Never dump 0x88400000..0x88800000 or the slim's high 32 MB.
 */
static u32 g_bounce[0x8000 / 4];

static void dump_region(const char *path, u32 base, u32 size, int report)
{
	u32 t = now_us(), off;
	int total = 0, r = 0;
	SceUID fd;

	status(path, base);
	fd = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0644);
	if (fd >= 0) {
		for (off = 0; off < size; off += sizeof(g_bounce)) {
			u32 n = size - off < sizeof(g_bounce) ? size - off : sizeof(g_bounce), k;
			volatile u32 *src = (volatile u32 *)(base + off);
			for (k = 0; k < n / 4; k++)
				g_bounce[k] = src[k];
			r = sceIoWrite(fd, g_bounce, n);
			if (r < 0)
				break;
			total += r;
		}
		sceIoClose(fd);
	}
	status(" done, bytes", total);
	if (!report)
		return;
	hput("dump "); hput(path); hput(" base="); hhex(base); hput(" fd="); hhex(fd);
	hput(" bytes="); hdec(total); hput(" lastrc="); hhex(r);
	hput(" us="); hdec(now_us() - t); hput("\n");
}

/* PSP system threads (HOME menu, dialogs).  Their presence means POPS has
 * paused the guest on purpose; they must never be suspended. */
static int is_system_thread(const char *name)
{
	return strncmp(name, "Sce", 3) == 0;
}

static int system_menu_open(void)
{
	static SceUID ids[MAXTH];
	int count = 0, i;

	if (sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids, MAXTH, &count) < 0)
		return 0;
	if (count > MAXTH)
		count = MAXTH;
	for (i = 0; i < count; i++) {
		SceKernelThreadInfo ti;
		memset(&ti, 0, sizeof(ti));
		ti.size = sizeof(ti);
		if (sceKernelReferThreadStatus(ids[i], &ti) != 0)
			continue;
		if (strncmp(ti.name, "SceDialog", 9) == 0 || strcmp(ti.name, "ScePafJob") == 0)
			return 1;
	}
	return 0;
}

static void hang_report(u32 t_up, u32 still_us, u32 sig)
{
	static SceUID ids[MAXTH];
	int count = 0, i, r;

	g_hang = 1;
	g_no_ms0 = 1;		/* v8: from here on, host0 only (see below) */
	g_hlen = 0;
	hput("HANG uptime_ms="); hdec(t_up / 1000); hput(" still_ms="); hdec(still_us / 1000);
	hput(" sig="); hhex(sig); hput(" vcount="); hdec(sceDisplayGetVcount()); hput("\n");
	hput("vec80=");
	for (i = 0; i < 4; i++) {
		hhex(((volatile u32 *)PS1RAM_BASE)[0x80 / 4 + i]);
		hput(i < 3 ? "," : "\n");
	}
	log_modules();
	snapshot('A');
	sceKernelDelayThread(1000000);
	snapshot('B');

	/* freeze POPS: every user thread */
	sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids, MAXTH, &count);
	if (count > MAXTH)
		count = MAXTH;
	for (i = 0; i < count; i++) {
		SceKernelThreadInfo ti;
		memset(&ti, 0, sizeof(ti));
		ti.size = sizeof(ti);
		if (sceKernelReferThreadStatus(ids[i], &ti) != 0)
			continue;
		if (!(ti.attr & PSP_THREAD_ATTR_USER) || ids[i] == g_wd_thid || ids[i] == g_log_thid
		    || is_system_thread(ti.name))
			continue;
		r = sceKernelSuspendThread(ids[i]);
		hput("suspend '"); hput(ti.name); hput("' rc="); hhex(r); hput("\n");
	}
	snapshot('C');
	hput("ps1 sig after suspend="); hhex(ram_sig()); hput("\n");

	/* v8: NOTHING to ms0 after a hang.  With POPS suspended mid-ISO-read
	 * the stick can stay locked, and the ms0 copy of this report blocked
	 * every dump behind it (Eggs of Steel run 2: hang.txt arrived, then
	 * nothing, stick LED busy for minutes).  host0 only. */
	g_no_ms0 = 1;
	r = write_file("host0:/hang.txt", g_hbuf, g_hlen);

	g_hlen = 0;
	hput("== dumps\n");
	dump_region("host0:/hang_ps1ram.bin", PS1RAM_BASE, PS1RAM_SIZE, 1);
	dump_region("host0:/hang_scratch.bin", 0x00010000, 0x4000, 1);
	dump_region("host0:/hang_vram.bin", 0x44000000, 0x200000, 1);
	dump_region("host0:/hang_kram.bin", 0x88000000, 0x400000, 1);
	dump_region("host0:/hang_uram.bin", 0x88800000, 0x1800000, 1);
	hput("== done\n");
	write_file("host0:/hang_dumps.txt", g_hbuf, g_hlen);
	g_dumps_done = 1;
	status("hang dumps done", 0);
}

static int wd_thread(SceSize args, void *argp)
{
	u32 t0, t, last, s, changed;
	int i;

	for (i = 0; i < 200 && !sceKernelFindModuleByName("pops"); i++)
		sceKernelDelayThread(50000);
	t0 = now_us();
	last = ram_sig();
	changed = t0;
	status("watchdog armed, sig", last);
	sceKernelSetAlarm(100000, beacon_alarm, NULL);
	for (;;) {
		sceKernelDelayThread(WD_PERIOD_US);
		g_wd_beat++;
		fb_cache();
		s = ram_sig();
		t = now_us();
		if (g_trig_phase || system_menu_open()) {	/* POPS is paused on purpose */
			last = s;
			changed = t;
			continue;
		}
		if (s != last) {
			last = s;
			changed = t;
			continue;
		}
		if (t - t0 < WD_ARM_US || t - changed < WD_STILL_US)
			continue;
		hang_report(t - t0, t - changed, s);
		break;
	}
	return 0;
}


/*
 * ---------------------------------------------------------------------
 * v6: dump on demand.  Press L (the PSP left shoulder button) and every
 * POPS thread is suspended, so all regions come from one instant:
 *   trigN_vram.bin     PSP VRAM 0x44000000, 2 MB  (FIRST: the screen as shown)
 *   trigN_ps1ram.bin   PS1 RAM, 2 MB  (the game's ordering tables, primitives)
 *   trigN_scratch.bin  PS1 scratchpad
 *   trigN_uram.bin     PSP user RAM 0x88800000, 24 MB  (POPS: emulated GPU/VRAM)
 *   trigN.txt          framebuffer address/width/format, vcount, timings,
 *                      a 1 s guest PC/$ra profile taken BEFORE the freeze,
 *                      and the guest registers + stack at the freeze
 * then POPS is resumed.  Release L before the next press counts.  The
 * beacon stays off the framebuffer until VRAM is captured, then blinks
 * YELLOW until the dump is finished.  N counts from 1 per boot.
 * ---------------------------------------------------------------------
 */
typedef int (*ctrlpeek_fn)(SceCtrlData *, int);
static volatile int g_host_ok;
static SceUID g_trig_thid = -1;


/* PS1 guest registers as the BIOS saved them at the last guest exception:
 * *(0x80000108) -> PCB, *PCB -> TCB, r0..r31 at TCB+8, then EPC HI LO SR
 * CAUSE (see tools/tcbregs.py).  Returns NULL if no plausible TCB. */
static volatile u32 *ps1_w(u32 a) { return (volatile u32 *)(PS1RAM_BASE + (a & 0x1FFFFC)); }

static volatile u32 *guest_regs(void)
{
	u32 pcb = *ps1_w(0x80000108), tcb;
	if ((pcb & 0x1FFFFFFF) >= 0x200000)
		return NULL;
	tcb = *ps1_w(pcb);
	if ((tcb & 0x1FFFFFFF) >= 0x200000 || (tcb & 3))
		return NULL;
	return ps1_w(tcb + 8);
}

/* v6: one second of guest PC sampling before the freeze.  Each guest
 * interrupt re-saves the registers, so sampling the saved EPC/$ra every
 * ~1 ms gives a profile of where the main thread is: the loop and its
 * caller.  'n' counts samples (time-weighted), 'new' counts how often the
 * value appeared afresh (one per interrupt that landed there). */
#define PROF_MAX 96
static struct { u32 epc, ra, sp, n, fresh; } g_prof[PROF_MAX];

static void guest_profile(u32 us)
{
	u32 t0 = now_us(), pe = 0, pr = 0, ps = 0, total = 0, lost = 0;
	int used = 0, i;
	while (now_us() - t0 < us) {
		volatile u32 *r = guest_regs();
		sceKernelDelayThread(1000);
		if (!r)
			continue;
		{
			u32 epc = r[32], ra = r[31], sp = r[29];
			int fresh = epc != pe || ra != pr || sp != ps;
			pe = epc; pr = ra; ps = sp;
			total++;
			for (i = 0; i < used; i++)
				if (g_prof[i].epc == epc && g_prof[i].ra == ra)
					break;
			if (i == used) {
				if (used == PROF_MAX) { lost++; continue; }
				g_prof[used].epc = epc; g_prof[used].ra = ra; g_prof[used].sp = sp;
				g_prof[used].n = 0; g_prof[used].fresh = 0;
				used++;
			}
			g_prof[i].n++;
			g_prof[i].fresh += fresh;
		}
	}
	hput("== guest PC profile: samples="); hdec(total); hput(" distinct="); hdec(used);
	hput(" overflow="); hdec(lost); hput("\n");
	for (i = 0; i < used; i++) {
		hput("  epc="); hhex(g_prof[i].epc); hput(" ra="); hhex(g_prof[i].ra);
		hput(" sp="); hhex(g_prof[i].sp); hput(" n="); hdec(g_prof[i].n);
		hput(" new="); hdec(g_prof[i].fresh); hput("\n");
	}
}

static void guest_regs_line(void)
{
	static const char *nm[37] = { "zr","at","v0","v1","a0","a1","a2","a3","t0","t1","t2","t3",
		"t4","t5","t6","t7","s0","s1","s2","s3","s4","s5","s6","s7","t8","t9","k0","k1",
		"gp","sp","fp","ra","epc","hi","lo","sr","cause" };
	volatile u32 *r = guest_regs();
	int i;
	if (!r) { hput("== guest regs: no plausible TCB\n"); return; }
	hput("== guest regs at freeze (last exception)\n");
	for (i = 0; i < 37; i++) {
		hput(nm[i]); hput("="); hhex(r[i]); hput(i % 8 == 7 || i == 36 ? "\n" : " ");
	}
	hput("stack (sp-8..sp+0x78):");
	{
		u32 sp = r[29];
		if ((sp & 0x1FFFFFFF) < 0x200000)
			for (i = -2; i < 32; i++) { hput(" "); hhex(*ps1_w(sp + 4 * i)); }
	}
	hput("\n");
}

static void trig_dump(u32 n)
{
	static SceUID ids[MAXTH], held[MAXTH];
	char path[64], *p;
	int count = 0, nheld = 0, i;
	u32 t = now_us(), fb = g_fb_addr;

	g_hlen = 0;
	guest_profile(1000000);		/* game still running: where is it? */
	t = now_us();
	g_trig_phase = 1;
	g_no_ms0 = 1;
	sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids, MAXTH, &count);
	if (count > MAXTH)
		count = MAXTH;
	for (i = 0; i < count; i++) {
		SceKernelThreadInfo ti;
		memset(&ti, 0, sizeof(ti));
		ti.size = sizeof(ti);
		if (sceKernelReferThreadStatus(ids[i], &ti) != 0 || !(ti.attr & PSP_THREAD_ATTR_USER))
			continue;
		if (sceKernelSuspendThread(ids[i]) == 0)
			held[nheld++] = ids[i];
	}
	fb_cache();

	hput("TRIG "); hdec(n); hput(" vcount="); hdec(sceDisplayGetVcount());
	hput(" fb_shown="); hhex(fb); hput(" fb_now="); hhex(g_fb_addr);
	hput(" fb_width="); hdec(g_fb_width); hput(" fb_fmt="); hdec(g_fb_fmt);
	hput(" (0=5650 1=5551 2=4444 3=8888) suspended="); hdec(nheld); hput("\n");
	guest_regs_line();

#define TRIG_PATH(suffix) do { p = put_str(path, "host0:/trig"); p = put_dec(p, n); \
		p = put_str(p, suffix); *p = 0; } while (0)
	TRIG_PATH("_vram.bin");
	dump_region(path, 0x44000000, 0x200000, 1);
	g_trig_phase = 2;
	TRIG_PATH("_ps1ram.bin");
	dump_region(path, PS1RAM_BASE, PS1RAM_SIZE, 1);
	TRIG_PATH("_scratch.bin");
	dump_region(path, 0x00010000, 0x4000, 1);
	TRIG_PATH("_uram.bin");
	dump_region(path, 0x88800000, 0x1800000, 1);

	for (i = 0; i < nheld; i++)
		sceKernelResumeThread(held[i]);
	g_no_ms0 = 0;
	hput("resumed "); hdec(nheld); hput(" threads, total_us="); hdec(now_us() - t); hput("\n");
	TRIG_PATH(".txt");
#undef TRIG_PATH
	write_file(path, g_hbuf, g_hlen);
	status("trigger dump done", n);
	g_trig_phase = 0;
}

static int trig_thread(SceSize args, void *argp)
{
	ctrlpeek_fn peek = NULL;
	SceCtrlData pad;
	u32 n = 0;
	int was_down = 1, i;	/* 1: a held button at start does not fire */

	for (i = 0; i < 200 && !sceKernelFindModuleByName("pops"); i++)
		sceKernelDelayThread(50000);
	peek = (ctrlpeek_fn)sctrlHENFindFunction("sceController_Service", "sceCtrl",
						 NID_sceCtrlPeekBufferPositive);
	if (!peek)
		peek = (ctrlpeek_fn)sctrlHENFindFunction("sceController_Service", "sceCtrl_driver",
							 NID_sceCtrlPeekBufferPositive);
	status("trigger: sceCtrlPeekBufferPositive at", (u32)peek);
	if (!peek)
		return 0;
	for (;;) {
		int down;
		sceKernelDelayThread(30000);
		memset(&pad, 0, sizeof(pad));
		if (peek(&pad, 1) < 0)
			continue;
		down = (pad.Buttons & PSP_CTRL_LTRIGGER) != 0;
		if (down && !was_down && g_host_ok && !g_hang)
			trig_dump(++n);
		was_down = down;
	}
	return 0;
}

/* compact user-thread list for the heartbeat line */
static char *put_threads(char *p, char *end)
{
	static SceUID ids[MAXTH];
	int count = 0, i;

	if (sceKernelGetThreadmanIdList(SCE_KERNEL_TMID_Thread, ids, MAXTH, &count) < 0)
		return p;
	if (count > MAXTH)
		count = MAXTH;
	for (i = 0; i < count && p < end - 64; i++) {
		SceKernelThreadInfo ti;
		const char *n;
		memset(&ti, 0, sizeof(ti));
		ti.size = sizeof(ti);
		if (sceKernelReferThreadStatus(ids[i], &ti) != 0 || !(ti.attr & PSP_THREAD_ATTR_USER))
			continue;
		*p++ = ' ';
		for (n = ti.name; *n && n < ti.name + 20; n++)
			*p++ = *n;
		*p++ = ':';
		p = put_dec(p, ti.status);
		*p++ = ':';
		p = put_dec(p, ti.waitType);
		*p++ = ':';
		p = put_hex(p, ti.runClocks.low);
	}
	return p;
}

/*
 * v5: dedicated drain thread, ~1 ms latency.  The PSP dies outright (a
 * timer-interrupt beacon freezes), so whatever has not reached the PC by
 * then is lost: drain as soon as records appear.
 */
static volatile SceUID g_logfd = -1;
static SceUID g_drain_thid = -1;

static int drain_thread(SceSize args, void *argp)
{
	for (;;) {
		if (g_ring && g_logfd >= 0 && g_ring[1] != g_tail)
			drain_ring(g_logfd);
		else
			sceKernelDelayThread(1000);
	}
	return 0;
}

static int main_thread(SceSize args, void *argp)
{
	SceUID logfd = -1;
	u32 tick = 0;
	usbstart_fn usb_start;
	usbactivate_fn usb_activate;
	usbgetstate_fn usb_getstate;
	SceUID fd = -1;
	u32 t0, seq = 0, tries = 0, last_write_us = 0;
	int i, r, dumped15 = 0, dumped45 = 0;

	sceIoRemove(STATUS_PATH);
	status("pslog start", 0);

	for (i = 0; i < 200 && !sceKernelFindModuleByName("pops"); i++)
		sceKernelDelayThread(50000);
	status("pops module seen", sceKernelFindModuleByName("pops") != NULL);

	if (!sceKernelFindModuleByName("sceUSB_Driver")) {
		r = load_start("flash0:/kd/usb.prx");
		status("usb.prx was not loaded; load_start", r);
	} else {
		status("usb.prx already loaded", 0);
	}

	r = load_start(HOSTFS_PRX);
	status("usbhostfs.prx load_start", r);

	usb_start = (usbstart_fn)sctrlHENFindFunction("sceUSB_Driver", "sceUsb", NID_sceUsbStart);
	usb_activate = (usbactivate_fn)sctrlHENFindFunction("sceUSB_Driver", "sceUsb", NID_sceUsbActivate);
	usb_getstate = (usbgetstate_fn)sctrlHENFindFunction("sceUSB_Driver", "sceUsb", NID_sceUsbGetState);
	status("sceUsbStart at", (u32)usb_start);
	status("sceUsbActivate at", (u32)usb_activate);
	status("sceUsbGetState at", (u32)usb_getstate);
	if (!usb_start || !usb_activate)
		return 0;

	status("sceUsbStart(bus)", usb_start(USBBUS_NAME, 0, NULL));
	status("sceUsbStart(hostfs)", usb_start(HOSTFS_NAME, 0, NULL));
	status("sceUsbActivate(0x1C9)", usb_activate(HOSTFS_PID));
	if (usb_getstate)
		status("sceUsbGetState", usb_getstate());

	while (fd < 0) {
		fd = sceIoOpen("host0:/pslog.txt", PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0644);
		if (fd < 0) {
			if (tries == 0)
				status("host0 open failed (will retry)", fd);
			tries++;
			sceKernelDelayThread(500000);
		}
	}
	status("host0 open ok, retries", tries);
	if (usb_getstate)
		status("sceUsbGetState", usb_getstate());

	logfd = sceIoOpen("host0:/ps1log.bin", PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0644);
	status("host0 ps1log.bin open", logfd);
	g_logfd = logfd;
	g_host_ok = 1;

	t0 = now_us();
	for (;;) {
		volatile u32 *ram = (volatile u32 *)PS1RAM_BASE;
		char line[1536], *p = line;
		u32 t = now_us(), sum = 0, sum_us, w;

		/* 20 ms tick; the drain thread owns the ring (v5) */
		if (tick++ % 50) {
			sceKernelDelayThread(20000);
			continue;
		}
		if (!g_ring) {
			volatile u32 *r = find_ring();
			if (r) {
				/* v8: drain what is still in the ring.  v5..v7 started at the
				 * head, so a burst published before the 1 s discovery tick
				 * (Eggs of Steel: all of it) never reached ps1log.bin. */
				g_tail = r[1] > r[2] ? r[1] - r[2] : 0;
				g_ring = r;
				status("guest ring found at", (u32)g_ring);
				status("guest ring head at discovery", g_ring[1]);
			}
		}

		for (i = 0; i < PS1RAM_SIZE / 4; i += 64)
			sum = sum * 31 + ram[i];
		sum_us = now_us() - t;

		p = put_str(p, "hb ");
		p = put_dec(p, seq);
		p = put_str(p, " ms=");
		p = put_dec(p, (t - t0) / 1000);
		p = put_str(p, " vcount=");
		p = put_dec(p, sceDisplayGetVcount());
		p = put_str(p, " ramsum=");
		p = put_hex(p, sum);
		p = put_str(p, " sum_us=");
		p = put_dec(p, sum_us);
		p = put_str(p, " vec80=");
		for (i = 0; i < 4; i++) {
			p = put_hex(p, ram[0x80 / 4 + i]);
			*p++ = i < 3 ? ',' : ' ';
		}
		p = put_str(p, "prev_write_us=");
		p = put_dec(p, last_write_us);
		p = put_str(p, " ring=");
		p = put_hex(p, (u32)g_ring);
		p = put_str(p, " head=");
		p = put_dec(p, g_ring ? g_ring[1] : 0);
		p = put_str(p, " tail=");
		p = put_dec(p, g_tail);
		p = put_str(p, " hang=");
		p = put_dec(p, g_hang);
		p = put_threads(p, line + sizeof(line));
		*p++ = '\n';

		w = now_us();
		r = sceIoWrite(fd, line, p - line);
		last_write_us = now_us() - w;
		if (r < 0) {
			status("heartbeat write failed", r);
			sceIoClose(fd);
			fd = -1;
			while (fd < 0) {
				sceKernelDelayThread(500000);
				fd = sceIoOpen("host0:/pslog.txt", PSP_O_WRONLY | PSP_O_CREAT | PSP_O_APPEND, 0644);
			}
			status("host0 reopened", fd);
		}
		seq++;

		if (!dumped15 && t - t0 > 15000000) {
			dump_ram(fd, "host0:/ram15.bin");
			dumped15 = 1;
		}
		if (!dumped45 && !g_hang && t - t0 > 60000000) {
			/* healthy reference for diffing against the hang dumps */
			dump_ram(fd, "host0:/ram60.bin");
			dump_region("host0:/ref_kram.bin", 0x88000000, 0x400000, 0);
			/* ref_uram: untested on hardware, kept out of the pre-hang path */
			dumped45 = 1;
		}

		sceKernelDelayThread(20000);
	}
	return 0;
}

int module_start(SceSize args, void *argp)
{
	g_log_thid = sceKernelCreateThread("pslog", main_thread, 0x40, 0x4000, 0, NULL);
	if (g_log_thid >= 0)
		sceKernelStartThread(g_log_thid, 0, NULL);
	g_drain_thid = sceKernelCreateThread("pslog_drain", drain_thread, 0x0C, 0x2000, 0, NULL);
	if (g_drain_thid >= 0)
		sceKernelStartThread(g_drain_thid, 0, NULL);
	g_trig_thid = sceKernelCreateThread("pslog_trig", trig_thread, 0x0B, 0x2000, 0, NULL);
	if (g_trig_thid >= 0)
		sceKernelStartThread(g_trig_thid, 0, NULL);
	g_wd_thid = sceKernelCreateThread("pslog_wd", wd_thread, WD_PRIO, 0x4000, 0, NULL);
	if (g_wd_thid >= 0)
		sceKernelStartThread(g_wd_thid, 0, NULL);
	return 0;
}

int module_stop(SceSize args, void *argp)
{
	return 0;
}

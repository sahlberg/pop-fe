#ifndef DIAG_H
#define DIAG_H
#include <pspkernel.h>
#include <pspctrl.h>
void lputs(const char *s);
void lhex(const char *name, unsigned int v);
void lflush_now(void);
int diag_install(const char *dir);
extern int g_dump;
extern int g_ss;
extern volatile int g_ss_logging;
extern volatile int g_vc_off;
extern unsigned int g_pops_text;

void ss_menu_peek(SceCtrlData *pad, int n);
void ss_pick_input(SceCtrlData *pad, int n);
extern int g_slot;
int ss_init(const char *dir);
int ss_save(void);
int ss_load(void);
u32 *ss_ctx(void);
void ss_log(const char *s);
void ss_loghex(const char *n, u32 v);
void ss_logflush(void);
u32 ss_find_pops(void);
int ss_menu_install(u32 text);
int ss_menu_added(void);
int ss_menu_site(u32 site);
int raw_install(void);
int raw_mode(void);
int lzrc_install(void);
int pops_find(SceKernelModuleInfo *mi);
void pops_find_log(void);
u32 ss_cfg(void);
u32 ss_cfg_size(void);
void ss_cfg_sanitize(void);
int raw_calls(void);
#endif

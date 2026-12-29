# pop-fe DATA.PSP launcher (user mode, no libc).  Toolchain: /data/sahlberg/PSP/pspdev
TARGET = datapsp
OBJS = main.o diag.o savestate.o menu.o rawfix.o rawentry.o lzrcfix.o popsfind.o sjlj.o imports.o

CFLAGS = -Os -G0 -Wall -fno-builtin
ASFLAGS = $(CFLAGS)

BUILD_PRX = 1

LIBS = -nostdlib -lpspkubridge -lpspge -lpspdisplay -lpspctrl -lpspuser -lpspsdk -lpspmodinfo

PSPSDK = $(shell psp-config --pspsdk-path)
include $(PSPSDK)/lib/build_prx.mak

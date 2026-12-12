# POPFEK.PRX: kernel side of the pop-fe launcher.  Toolchain: /data/sahlberg/PSP/pspdev
TARGET = popfek
OBJS = main.o exports.o

CFLAGS = -Os -G0 -Wall -fno-builtin
ASFLAGS = $(CFLAGS)

BUILD_PRX = 1
PRX_EXPORTS = exports.exp

USE_KERNEL_LIBC = 1
USE_KERNEL_LIBS = 1

LIBS = -lpspsystemctrl_kernel

PSPSDK = $(shell psp-config --pspsdk-path)
include $(PSPSDK)/lib/build_prx.mak

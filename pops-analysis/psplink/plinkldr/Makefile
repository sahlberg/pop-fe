# plinkldr.prx: loads usb.prx then psplink.prx under POPS.  Toolchain: /data/sahlberg/PSP/pspdev
TARGET = plinkldr
OBJS = main.o

CFLAGS = -Os -G0 -Wall -fno-builtin-printf
ASFLAGS = $(CFLAGS)

BUILD_PRX = 1

USE_KERNEL_LIBC = 1
USE_KERNEL_LIBS = 1

LIBS = -lpsploadcore_kernel_660

PSPSDK = $(shell psp-config --pspsdk-path)
include $(PSPSDK)/lib/build_prx.mak

# pslog.prx: POPS USB telemetry viability test.  Toolchain: /data/sahlberg/PSP/pspdev
TARGET = pslog
OBJS = main.o exports.o

CFLAGS = -Os -G0 -Wall -fno-builtin-printf -mno-check-zero-division
ASFLAGS = $(CFLAGS)

BUILD_PRX = 1
PRX_EXPORTS = exports.exp

USE_KERNEL_LIBC = 1
USE_KERNEL_LIBS = 1

LIBS = -lpspsystemctrl_kernel -lpspthreadman_kernel_660 -lpspsysmem_kernel_660 -lpsploadcore_kernel_660

PSPSDK = $(shell psp-config --pspsdk-path)
include $(PSPSDK)/lib/build_prx.mak

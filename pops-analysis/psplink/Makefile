# psplink for POPS (pop-fe debugger).  Toolchain: export PATH=<pspdev>/bin:$PATH
# Builds psplink/psplink.prx, usbhostfs/usbhostfs.prx and plinkldr/plinkldr.prx.
.PHONY: all clean
all:
	$(MAKE) -C libusbhostfs_driver all
	$(MAKE) -C usbhostfs all PSP_FW_VERSION=271
	$(MAKE) -C psplink all PSP_FW_VERSION=271
	$(MAKE) -C plinkldr all

clean:
	$(MAKE) -C libusbhostfs_driver clean
	$(MAKE) -C usbhostfs clean
	$(MAKE) -C psplink clean
	$(MAKE) -C plinkldr clean

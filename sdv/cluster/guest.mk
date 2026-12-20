# sdv/cluster/guest.mk -- the QNX guest's half of the cluster link.
#
#   make -f guest.mk qnx-cluster-guest [OUT=DIR]    qcc for aarch64le, after the SDP's environment is sourced on the PC:
#                                                  Windows: qnxsdp-env.bat   |   Linux: . qnxsdp-env.sh
#
# It includes the Makefile beside it, for its variables (the compiler, the variant, the flags, the portable
# link source) and its OUT rules: OUT defaults as there, an OUT inside the repository is refused by its text
# and by identity before anything is made, and the default goal stays the Makefile's first target. This file adds the
# one target. The binary is built with the SDP's compiler against the factory header, so it is QNX-derived and never
# enters the repository or CI; no Linux binary of the guest is built by any makefile (the tests build cl_guest.c
# themselves).

include $(dir $(lastword $(MAKEFILE_LIST)))Makefile

GUEST_SOURCES := $(addprefix $(HERE)/,qnx_cl_guest.c cl_guest.c cl_step.c cl_feed.c $(PORTABLE_LINK))

.PHONY: qnx-cluster-guest

qnx-cluster-guest:
	@test -n "$$QNX_TARGET" || { echo "qnx-cluster-guest: source the SDP's environment first" >&2; exit 1; }
	+@$(OUT_GUARD)
	mkdir -p "$(OUTDIR)"
	$(QCC) $(QNX_VARIANT) $(CLUSTER_CFLAGS) -o "$(OUTDIR)/qnx-cluster-guest" $(GUEST_SOURCES) -lsocket -lm

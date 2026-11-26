# sdv/cluster/Makefile -- the cluster's two back ends (the project's local design notes, not in this tree).
#
#   make cluster-sim [OUT=DIR]    the Linux back end, with gcc
#   make qnx-cluster [OUT=DIR]    the QNX back end, with qcc for aarch64le, after the SDP's environment is sourced
#                                 on the PC:  Windows: qnxsdp-env.bat   |   Linux: . qnxsdp-env.sh
#
# Both take the specification's flags, -std=c99 -Wall -Wextra -ffp-contract=off (so that gcc fuses no multiply-add on
# a target that has one), with -O2. Each binary is written to OUT and never into the tree: qnx-cluster is built with
# the SDP's compiler against libscreen, so it is QNX-derived and never enters the repository or CI. OUT defaults to a
# directory under $(HOME) and is taken as make's $(abspath) of it. An OUT inside the repository is refused before
# anything is made: by its text when make reads this file, and in the shell before mkdir (even under make -n) by
# identity, so that one reaching the repository under another spelling (another letter case where the file system
# ignores case, as the PC's does, or a symbolic link) is refused as well. Every target rebuilds from the sources.

HERE := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
REPO := $(abspath $(HERE)/../..)

GCC := gcc
QCC := qcc
QNX_VARIANT := -Vgcc_ntoaarch64le
CLUSTER_CFLAGS := -std=c99 -Wall -Wextra -ffp-contract=off -O2
PORTABLE := cl_step.c cl_feed.c cl_render.c
SIM_SOURCES := $(addprefix $(HERE)/,cluster_sim.c $(PORTABLE))
QNX_SOURCES := $(addprefix $(HERE)/,qnx_cluster.c cl_app.c $(PORTABLE))

OUT ?= $(HOME)/.cache/sdv-cluster

ifeq ($(origin OUT),file)
ifeq ($(strip $(HOME)),)
$(error HOME is not set: give OUT=DIR, a directory outside the repository)
endif
endif
ifeq ($(strip $(OUT)),)
$(error OUT is empty: give OUT=DIR, a directory outside the repository)
endif
ifneq ($(filter $(REPO) $(REPO)/%,$(abspath $(OUT))),)
$(error OUT is inside the repository: the binaries are built outside the tree)
endif
OUTDIR := $(abspath $(OUT))

# The refusal by identity, in the shell: the nearest directory of OUTDIR's that exists, resolved by pwd -P, and each
# of its parents up to the root are compared with the repository by test -ef (one directory: the same device and
# inode). OUTDIR is made only below that directory, so it is inside the repository only if that directory is.
SPELLING := OUT is inside the repository, under another spelling: the binaries are built outside the tree
OUT_GUARD = d="$(OUTDIR)"; \
	while [ ! -d "$$d" ]; do p=$$(dirname "$$d"); [ "$$p" != "$$d" ] || break; d=$$p; done; \
	d=$$(cd "$$d" 2>/dev/null && pwd -P) || { echo "OUT cannot be resolved: give OUT=DIR" >&2; exit 1; }; \
	while :; do \
		if [ "$$d" -ef "$(REPO)" ]; then echo "$(SPELLING)" >&2; exit 1; fi; \
		p=$$(dirname "$$d"); [ "$$p" != "$$d" ] || break; d=$$p; \
	done

.PHONY: cluster-sim qnx-cluster

cluster-sim:
	+@$(OUT_GUARD)
	mkdir -p "$(OUTDIR)"
	$(GCC) $(CLUSTER_CFLAGS) -o "$(OUTDIR)/cluster-sim" $(SIM_SOURCES) -lm

qnx-cluster:
	@test -n "$$QNX_TARGET" || { echo "qnx-cluster: source the SDP's environment first" >&2; exit 1; }
	+@$(OUT_GUARD)
	mkdir -p "$(OUTDIR)"
	$(QCC) $(QNX_VARIANT) $(CLUSTER_CFLAGS) -o "$(OUTDIR)/qnx-cluster" $(QNX_SOURCES) -lscreen -lsocket -lm

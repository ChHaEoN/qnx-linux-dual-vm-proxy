# sdv/cluster/Makefile -- the cluster's two back ends.
#
#   make cluster-sim [OUT=DIR]    the Linux back end, with gcc
#   make qnx-cluster [OUT=DIR]    the QNX back end, with qcc for aarch64le, after the SDP's environment is sourced
#                                 on the PC:  Windows: qnxsdp-env.bat   |   Linux: . qnxsdp-env.sh
#
# Both take the flags -std=c99 -Wall -Wextra -ffp-contract=off (so that gcc fuses no multiply-add on a target that
# has one), with -O2. Each binary is written to OUT and never into the tree: qnx-cluster is built with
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
# The cluster link's record and rules (cl_link.h), portable as the three above. qnx-cluster takes it for --source link
# (it reads the guest's record and draws it); cluster-sim does not, and its command line stays as it is.
PORTABLE_LINK := cl_link.c
# The renderer v2 (cl_r2.h), its glyph atlases and its budget check (cl_budget.h), and what it is run by: the mode
# (cl_mode.h), the backup source (cl_backup.h), the network link (cl_net.h) and all joined (cl_show.h), portable. qnx-cluster
# takes them for --renderer v2 and --budget-check; cluster-sim does not.
PORTABLE_R2 := cl_r2.c cl_r2_static.c cl_budget.c cl_show.c cl_net.c cl_layer.c cl_mode.c cl_backup.c
# --source score's loader of S-CORE's library (cl_load.h): it opens the library only when asked, so nothing is linked.
SCORE_LOADER := ../score/cl_load.c
SIM_SOURCES := $(addprefix $(HERE)/,cluster_sim.c $(PORTABLE))
QNX_SOURCES := $(addprefix $(HERE)/,qnx_cluster.c cl_app.c $(PORTABLE) $(PORTABLE_LINK) $(PORTABLE_R2) $(SCORE_LOADER))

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

# qnx-cluster links -lhyp, the SDP's host side of the hypervisor's shared memory, for the link's region (hyp_shm.h).
qnx-cluster:
	@test -n "$$QNX_TARGET" || { echo "qnx-cluster: source the SDP's environment first" >&2; exit 1; }
	+@$(OUT_GUARD)
	mkdir -p "$(OUTDIR)"
	$(QCC) $(QNX_VARIANT) $(CLUSTER_CFLAGS) -o "$(OUTDIR)/qnx-cluster" $(QNX_SOURCES) -lhyp -lscreen -lsocket -lm

# cl-super, the supervisor (cl_super.h): POSIX only. With gcc as it stands; for QNX, in the SDP's environment,
# make cl-super SUPER_CC="qcc -Vgcc_ntoaarch64le". It keeps the rules above on OUT.
.PHONY: cl-super

SUPER_CC ?= $(GCC)
SUPER_SOURCES := $(addprefix $(HERE)/,cl_super_main.c cl_super.c)

cl-super:
	+@$(OUT_GUARD)
	mkdir -p "$(OUTDIR)"
	$(SUPER_CC) $(CLUSTER_CFLAGS) -o "$(OUTDIR)/cl-super" $(SUPER_SOURCES)

# cl-sign, which says to the Orin that this board runs and whether its cluster posts pictures (cl_sign.h): POSIX only. As above,
# for QNX make cl-sign SUPER_CC="qcc -Vgcc_ntoaarch64le" SIGN_CXX="q++ -Vgcc_ntoaarch64le" SIGN_LIBS=-lsocket.
.PHONY: cl-sign

SIGN_CXX ?= g++
SIGN_LIBS ?=

cl-sign:
	+@$(OUT_GUARD)
	mkdir -p "$(OUTDIR)"
	$(SUPER_CC) $(CLUSTER_CFLAGS) -c -o "$(OUTDIR)/cl-sign-layer.o" "$(HERE)/cl_layer.c"
	$(SIGN_CXX) -std=gnu++17 -Wall -Wextra -O2 -fno-exceptions -fno-rtti -o "$(OUTDIR)/cl-sign" "$(HERE)/cl_sign.cpp" "$(OUTDIR)/cl-sign-layer.o" $(SIGN_LIBS)

# cluster-pc (cluster_pc.c): qnx-cluster's own sources but Screen's, behind a display in memory that writes pictures, to
# look at the cluster on a PC with gcc. It keeps the rules above on OUT.
.PHONY: cluster-pc

PC_SOURCES := $(HERE)/cluster_pc.c $(filter-out %/qnx_cluster.c,$(QNX_SOURCES))

cluster-pc:
	+@$(OUT_GUARD)
	mkdir -p "$(OUTDIR)"
	$(GCC) $(CLUSTER_CFLAGS) -o "$(OUTDIR)/cluster-pc" $(PC_SOURCES) -lm

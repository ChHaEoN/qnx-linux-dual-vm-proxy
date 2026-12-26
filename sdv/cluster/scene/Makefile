# sdv/cluster/scene/Makefile -- the street scene's core and its test driver on a PC.
#
#   make scene-offscreen OUT=DIR [GL_CFLAGS=-I...] [GL_LIBS=...] [EXTRA="-fsanitize=address,undefined"]
#
# OUT is a directory outside the repository and has no default. The core is compiled with no exceptions and no run-time types, which
# holds it to its own rule that none crosses its API. GL_CFLAGS and GL_LIBS say where EGL's and OpenGL ES's headers and libraries are
# when they are not in the compiler's own places.
#
#   make cluster-scene-pc OUT=DIR ...      the program with a window in memory (scene_pc.cpp), as above
#   make qnx-cluster-scene OUT=DIR         the program for QNX, aarch64le, in the SDP's environment (qnxsdp-env). The binary is
#                                          QNX-derived: it stays outside the tree and out of CI.

HERE := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
REPO := $(abspath $(HERE)/../../..)
CXX := g++
CC := gcc
GL_CFLAGS ?=
GL_LIBS ?= -lEGL -lGLESv2
EXTRA ?=
WARN := -Wall -Wextra -Wpedantic -Wshadow -Werror
CORE := scene scene_car scene_geom scene_mesh scene_ui
WRAP := malloc _Znwm _Znam _ZnwmRKSt9nothrow_t _ZnamRKSt9nothrow_t
comma := ,

ifeq ($(strip $(OUT)),)
$(error OUT is empty: give OUT=DIR, a directory outside the repository)
endif
ifneq ($(filter $(REPO) $(REPO)/%,$(abspath $(OUT))),)
$(error OUT is inside the repository: the binaries are built outside the tree)
endif
O := $(abspath $(OUT))
HEADERS := $(wildcard $(HERE)/*.hpp) $(HERE)/../cl_qm.h $(HERE)/../cl_step.h $(HERE)/../cl_feed.h $(HERE)/../cl_state.h $(HERE)/../cl_map.h $(HERE)/../cl_layer.h $(HERE)/../cl_car_ego.h

.PHONY: scene-offscreen
scene-offscreen: $(O)/scene-offscreen

$(addprefix $(O)/,$(addsuffix .o,$(CORE) scene_app)): $(O)/%.o: $(HERE)/%.cpp $(HEADERS)
	@mkdir -p "$(O)"
	$(CXX) -std=c++17 -O2 $(WARN) -fno-exceptions -fno-rtti -ffp-contract=off $(GL_CFLAGS) $(EXTRA) -c -o $@ $<

# The driver reads files with the standard library, so it has exceptions.
$(O)/scene_offscreen.o $(O)/scene_pc.o: $(O)/%.o: $(HERE)/%.cpp $(HEADERS)
	@mkdir -p "$(O)"
	$(CXX) -std=c++17 -O2 $(WARN) $(GL_CFLAGS) $(EXTRA) -c -o $@ $<

$(O)/cl_qm.o $(O)/cl_step.o $(O)/cl_feed.o $(O)/cl_map.o $(O)/cl_layer.o: $(O)/%.o: $(HERE)/../%.c $(HERE)/../%.h $(HEADERS)
	@mkdir -p "$(O)"
	$(CC) -std=c99 -O2 -Wall -Wextra -Werror $(EXTRA) -c -o $@ $<

$(O)/scene-offscreen: $(addprefix $(O)/,$(addsuffix .o,$(CORE) scene_offscreen cl_qm cl_step cl_feed cl_map))
	$(CXX) $(EXTRA) $(foreach w,$(WRAP),-Wl$(comma)--wrap=$(w)) -o $@ $^ $(GL_LIBS)

.PHONY: cluster-scene-pc
cluster-scene-pc: $(O)/cluster-scene-pc

$(O)/cluster-scene-pc: $(addprefix $(O)/,$(addsuffix .o,$(CORE) scene_app scene_pc cl_qm cl_step cl_feed cl_map cl_layer))
	$(CXX) $(EXTRA) -o $@ $^ $(GL_LIBS)

# One command from the sources each time: nothing of it is mixed with the PC's objects. q++ takes C files as C++, so qcc makes theirs.
.PHONY: qnx-cluster-scene
QNX_VARIANT := -Vgcc_ntoaarch64le
QNX_C := cl_qm cl_step cl_feed cl_map cl_layer

qnx-cluster-scene:
	@test -n "$$QNX_TARGET" || { echo "qnx-cluster-scene: source the SDP's environment first" >&2; exit 1; }
	@mkdir -p "$(O)/qnx"
	for f in $(QNX_C); do qcc $(QNX_VARIANT) -std=gnu99 -O2 -Wall -Wextra -Werror -c -o "$(O)/qnx/$$f.o" "$(HERE)/../$$f.c" || exit 1; done
	q++ $(QNX_VARIANT) -std=gnu++17 -O2 $(WARN) -fno-exceptions -fno-rtti -ffp-contract=off -o "$(O)/qnx-cluster-scene" \
		$(addprefix $(HERE)/,$(addsuffix .cpp,$(CORE) scene_app scene_screen)) $(addprefix "$(O)/qnx/,$(addsuffix .o",$(QNX_C))) \
		-lscreen -lEGL -lGLESv2 -lsocket -lm

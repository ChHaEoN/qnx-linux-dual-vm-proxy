"""The QNX side of sdv/score: the builder's arch qnx, with a stand-in bazel as tests/test_sdv_score.py has it, and the reader's
loader cl_load.c. The specification is in the project's design notes, not in this tree.

What is tested, and how:

- The builder: --sdp needed with --arch qnx and refused without it; the arguments Bazel gets; that the SDP's path is in no
  result; that a QNX build is run each time, since the digest does not cover the SDP; that a program with Linux's loader is
  no QNX result; the licence files that go with it (no libacl on QNX).
- The loader, built here by gcc for Linux: a missing library, each missing function, a refused configuration and a refused
  instance, each with one line and -1; that the threads a library starts during the open have SIGTERM, SIGINT and SIGUSR1
  blocked while the caller's own mask is as before; and the open and a datagram with the real library, in a box of
  tests/test_sdv_score.py (skipped without the binaries, failed under SDV_SCORE_REQUIRED=1).

What these tests do NOT show: the loader or the build on QNX or on a board. No QNX tool, header or binary is used here,
and the QNX build itself is made by hand; any timing; any safety property.
"""
from __future__ import annotations

import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest
import test_sdv_score as ts
from test_sdv_score import ARM_LOADER, PI4, PI4_SPEC, SCORE, bs, elf

# Fixtures of the other file, used here by name.
binaries, box, clone, probe = ts.binaries, ts.box, ts.clone, ts.probe

QNX_LOADER = b"/usr/lib/ldqnx-64.so.2\0"


# ============================================================ build_score.py --arch qnx

@pytest.fixture
def sdp(tmp_path):
    d = tmp_path / "sdp"
    d.mkdir()
    (d / "BUILD.bazel").write_text("# a stand-in\n", encoding="ascii")
    return d


def _qnx(clone, sdp):
    return bs.main(["build", "--clone", str(clone), "--arch", "qnx", "--sdp", str(sdp)])


def test_a_qnx_build_takes_upstream_s_configuration_and_the_sdp_in_place_of_its_download(clone, sdp, tmp_path):
    stub = tmp_path / "stub"
    (stub / "elf").write_bytes(elf(183, QNX_LOADER))
    assert _qnx(clone, sdp) == 0
    (args,) = (stub / "args").read_text().splitlines()
    assert (" -c opt --config=qnx_arm64 --override_repository=score_bazel_cpp_toolchains++gcc+"
            "score_qcc_aarch64_toolchain_pkg=%s --jobs=4 " % sdp) in args
    out = bs.built("qnx")
    assert out == tmp_path / "cache" / "qnx" / bs.sources_digest() and bs.built("arm64") is None
    assert out is not None and sorted(p.name for p in out.iterdir()) == [
        "LICENSE", "NOTICE", "SHA256SUMS", "baselibs.NOTICE", "cl-gw", "libcl_score.so"]
    assert all(str(sdp).encode() not in p.read_bytes() for p in out.iterdir())
    assert not (clone / bs.PACKAGE).exists()
    assert _qnx(clone, sdp) == 0
    assert len((stub / "args").read_text().splitlines()) == 2, "the digest does not cover the SDP: it is run again"
    (stub / "fail").touch()
    assert _qnx(clone, sdp) == 1 and bs.built("qnx") is None, "nor does the old set stand for a build that failed"


@pytest.mark.parametrize("arch", ["amd64", "arm64", "qnx"])
def test_sdp_is_needed_with_qnx_and_refused_without_it(clone, sdp, tmp_path, capsys, arch):
    argv = ["build", "--clone", str(clone), "--arch", arch] + ([] if arch == "qnx" else ["--sdp", str(sdp)])
    assert bs.main(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("build_score: --sdp: ") and str(sdp) not in err
    assert not (tmp_path / "stub" / "args").exists() and not (tmp_path / "cache").exists()


def test_a_directory_with_no_build_file_is_no_sdp(clone, sdp, tmp_path, capsys):
    (sdp / "BUILD.bazel").unlink()
    assert _qnx(clone, sdp) == 2
    assert "BUILD.bazel" in capsys.readouterr().err and not (tmp_path / "stub" / "args").exists()


@pytest.mark.parametrize("what", [elf(183, ARM_LOADER), elf(62, QNX_LOADER), elf(183, QNX_LOADER, bits=1)],
                         ids=["Linux's loader", "amd64", "32 bits"])
def test_a_program_of_another_system_is_no_qnx_result(clone, sdp, tmp_path, what):
    (tmp_path / "stub" / "elf").write_bytes(what)
    assert _qnx(clone, sdp) == 1
    assert bs.built("qnx") is None and not list((tmp_path / "cache").rglob("cl-gw"))


def test_only_cl_gw_on_qnx_names_the_socket_library():
    overlay = (SCORE / "BUILD.overlay").read_text(encoding="ascii")
    gateway = overlay[overlay.index('name = "cl-gw"'):]
    assert 'linkopts = select({"@platforms//os:qnx": ["-lsocket"], "//conditions:default": []}),' in gateway
    assert overlay.count("-lsocket") == 1


# ============================================================ cl_load.c

DRIVER_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "cl_load.h"

static void mask(const char *who)
{
	sigset_t s;

	pthread_sigmask(SIG_BLOCK, NULL, &s);
	printf("%s %d%d%d%d\n", who, sigismember(&s, SIGTERM), sigismember(&s, SIGINT), sigismember(&s, SIGUSR1),
		sigismember(&s, SIGUSR2));
}

/* driver LIB CONFIG INSTANCE [wait]: the masks, the open, and one datagram (with wait: awaited). */
int main(int argc, char **argv)
{
	const struct timespec ms = { 0, 1000000 };
	unsigned char buf[CL_SCORE_BYTES];
	cl_load l = { 0 };
	uint64_t late = 0, bad = 0;
	struct timespec ts;
	sigset_t s;
	size_t len = 0;
	int r;

	(void)argc;
	setvbuf(stdout, NULL, _IOLBF, BUFSIZ);
	sigemptyset(&s);
	sigaddset(&s, SIGUSR2);
	pthread_sigmask(SIG_SETMASK, &s, NULL);
	r = cl_load_open(&l, argv[1], argv[2], argv[3]);
	mask("main");
	printf("open %d %s\n", r, l.rx || l.take || l.rx_counts || l.rx_close ? "set" : "untouched");
	if (r != 0)
		return 1;
	do {
		nanosleep(&ms, NULL);
		clock_gettime(CLOCK_MONOTONIC, &ts);
		r = l.take(l.rx, (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec, buf, sizeof buf, &len);
	} while (r == 0 && argc == 5);
	l.rx_counts(l.rx, &late, &bad);
	printf("take %d %.*s late %d bad %d\n", r, (int)len, (const char *)buf, (int)late, (int)bad);
	l.rx_close(l.rx);
	return 0;
}
"""

# A library of cl_score.h's reader with no S-CORE. Its init starts a thread, as S-CORE does, which prints its mask.
STUB_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>

#include "cl_score.h"

struct cl_score_rx { int n; };
static struct cl_score_rx one;

void *thread(void *arg)
{
	sigset_t s;

	pthread_sigmask(SIG_BLOCK, NULL, &s);
	printf("thread %d%d%d%d\n", sigismember(&s, SIGTERM), sigismember(&s, SIGINT), sigismember(&s, SIGUSR1),
		sigismember(&s, SIGUSR2));
	return arg;
}

#ifndef NO_cl_score_init
int cl_score_init(const char *config)
{
	pthread_t t;

	printf("init %s\n", config);
	if (pthread_create(&t, NULL, thread, NULL) != 0 || pthread_join(t, NULL) != 0)
		return -1;
	return strcmp(config, "refused") ? 0 : -1;
}
#endif
#ifndef NO_cl_score_rx_open
cl_score_rx *cl_score_rx_open(const char *instance)
{
	printf("rx_open %s\n", instance);
	return strcmp(instance, "unknown") ? &one : NULL;
}
#endif
#ifndef NO_cl_score_take
int cl_score_take(cl_score_rx *rx, uint64_t now_ns, unsigned char *buf, size_t size, size_t *len)
{
	if (rx != &one || now_ns == 0 || size != CL_SCORE_BYTES)
		return -1;
	memcpy(buf, "abc", 3);
	*len = 3;
	return 1;
}
#endif
#ifndef NO_cl_score_rx_counts
void cl_score_rx_counts(const cl_score_rx *rx, uint64_t *late, uint64_t *bad)
{
	*late = rx == &one ? 5 : 0;
	*bad = 7;
}
#endif
#ifndef NO_cl_score_rx_close
void cl_score_rx_close(cl_score_rx *rx)
{
	printf("rx_close %d\n", rx == &one);
}
#endif
"""
FUNCTIONS = ("cl_score_init", "cl_score_rx_open", "cl_score_take", "cl_score_rx_counts", "cl_score_rx_close")


def _cc(out, source, *more):
    subprocess.run([ts._gcc(), *ts.CFLAGS, "-I", str(SCORE), "-o", str(out), str(source), *map(str, more), "-ldl", "-lpthread"],
                   check=True)
    return out


@pytest.fixture(scope="module")
def loader(tmp_path_factory):
    d = tmp_path_factory.mktemp("load")
    (d / "driver.c").write_text(DRIVER_C, encoding="ascii")
    (d / "stub.c").write_text(STUB_C, encoding="ascii")
    return _cc(d / "driver", d / "driver.c", SCORE / "cl_load.c")


def _stub(loader, out, *more):
    return _cc(out, loader.parent / "stub.c", "-shared", "-fPIC", *more)


def _load(loader, *argv):
    p = subprocess.run([str(loader), *map(str, argv)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=ts.WAIT_S)
    return p.returncode, p.stdout.splitlines(), p.stderr.splitlines()


def test_the_loader_opens_the_reader_with_three_signals_blocked_for_the_library_s_threads_only(loader, tmp_path):
    lib = _stub(loader, tmp_path / "lib.so")
    assert _load(loader, lib, "conf", "spec") == (0, [
        "init conf", "thread 1111", "rx_open spec",       # the caller's own blocked signal stays blocked too
        "main 0001", "open 0 set", "take 1 abc late 5 bad 7", "rx_close 1"], [])


@pytest.mark.parametrize("name", FUNCTIONS)
def test_a_library_without_one_of_the_five_functions_is_refused_before_any_is_called(loader, tmp_path, name):
    lib = _stub(loader, tmp_path / "lib.so", "-DNO_" + name)
    assert _load(loader, lib, "conf", "spec") == (
        1, ["main 0001", "open -1 untouched"], ["cl_load: a function of cl_score.h is missing in the library"])


@pytest.mark.parametrize("argv, called, line", [
    (("refused", "spec"), ["init refused", "thread 1111"], "cl_load: cl_score_init refused the configuration"),
    (("conf", "unknown"), ["init conf", "thread 1111", "rx_open unknown"], "cl_load: the configuration does not name the instance")])
def test_a_refusal_of_the_library_is_one_line_and_the_mask_is_put_back(loader, tmp_path, argv, called, line):
    lib = _stub(loader, tmp_path / "lib.so")
    assert _load(loader, lib, *argv) == (1, called + ["main 0001", "open -1 untouched"], [line])


def test_a_library_that_is_not_there_is_one_line(loader, tmp_path):
    rc, out, err = _load(loader, tmp_path / "no.so", "conf", "spec")
    assert (rc, out) == (1, ["main 0001", "open -1 untouched"])
    assert len(err) == 1 and err[0].startswith("cl_load: ") and "no.so" in err[0]


def test_the_loader_names_nothing_but_the_reader_s_five_functions_and_no_s_core_type():
    text = (SCORE / "cl_load.c").read_text(encoding="ascii")
    assert tuple(re.findall(r'symbol\(h, "(\w+)"', text)) == FUNCTIONS


def test_the_real_library_opens_through_the_loader_and_its_threads_have_the_three_signals_blocked(box, loader):
    shutil.copy(loader, box.dir / "driver")
    p = box.start("driver", "/srv/driver", box.bin / "libcl_score.so", PI4, PI4_SPEC, "wait")
    p.wait_line("open 0 set")
    assert p.lines("main ") == ["main 0001"]
    send = box.send(PI4_SPEC, PI4)
    end = time.monotonic() + ts.WAIT_S
    while p.p.poll() is None and time.monotonic() < end:    # again and again: one that a loaded host holds up is dropped as late
        send.say(b"hello".hex())
        time.sleep(0.05)
    assert p.p.wait(ts.WAIT_S) == 0
    assert re.fullmatch(r"take 1 hello late \d+ bad 0", *p.lines("take "))


def test_every_thread_s_core_starts_under_the_loader_blocks_the_three_signals(box, loader):
    shutil.copy(loader, box.dir / "driver")
    p = box.start("driver", "/srv/driver", box.bin / "libcl_score.so", PI4, PI4_SPEC, "wait")
    p.wait_line("open 0 set")
    three = sum(1 << (s - 1) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1))
    masks = {t.name: int(re.findall(r"(?m)^SigBlk:\s*([0-9a-f]+)$", (t / "status").read_text())[0], 16)
             for t in Path("/proc/%d/task" % p.p.pid).iterdir()}
    main = masks.pop(str(p.p.pid))
    assert main & three == 0 and masks and all(m & three == three for m in masks.values()), masks
    p.p.send_signal(signal.SIGTERM)
    assert p.p.wait(ts.WAIT_S) == -signal.SIGTERM, "the caller's own thread gets it"


def test_a_configuration_s_core_can_not_open_is_refused_through_the_loader(box, loader):
    shutil.copy(loader, box.dir / "driver")
    p = box.start("driver", "/srv/driver", box.bin / "libcl_score.so", "/srv/none.json", PI4_SPEC)
    assert p.p.wait(ts.WAIT_S) == 1
    assert "cl_load: cl_score_init refused the configuration" in p.text().splitlines()


# ============================================================ the README

def test_the_readme_s_section_on_qnx_names_the_build_and_what_the_host_needs():
    text = (SCORE / "README.md").read_text(encoding="utf-8")
    part = text[text.index("\n## On QNX\n"):].split("\n## ")[1]
    for word in ("--arch qnx --sdp ", "`fsevmgr`", "`/tmp_discovery`", "`cl_load.c`", "QEMU"):
        assert word in part, word

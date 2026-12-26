/*
 * ota_accepted.c -- the Pi 5 verifier past the signature, for fz_accepted.cpp (sdv/fuzz): the record of accepted releases, the pending
 * mark, a slot's link, and a whole slot whose signature this file calls good or bad.
 *
 * The verifier is one program that ends at a refusal. Its source is taken here as it is, with exit() made a jump back and what it
 * prints dropped. A refusal leaves its memory, its directory and its descriptors behind, as on the device where the process ends:
 * they are given back here after each command.
 */
#include <dirent.h>
#include <fcntl.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define FDS 16

static jmp_buf fz_back;
static void fz_exit(int code) __attribute__((noreturn));
static void fz_exit(int code)
{
	longjmp(fz_back, code == 0 ? 3 : code);
}

static void *fz_held[64];
static unsigned fz_nheld;
static DIR *fz_dir;
static int fz_fds[FDS], fz_nfds;	/* what it opened and has not closed: another thread of a sanitizer opens files too */

static void *fz_malloc(size_t n)
{
	void *p = fz_nheld < sizeof fz_held / sizeof fz_held[0] ? malloc(n) : NULL;

	if (p != NULL)
		fz_held[fz_nheld++] = p;
	return p;
}

static void fz_free(void *p)
{
	unsigned i;

	if (p == NULL)
		return;
	for (i = 0; i < fz_nheld; i++)
		if (fz_held[i] == p) {
			fz_held[i] = fz_held[--fz_nheld];
			free(p);
			return;
		}
	abort();		/* freed twice, or never allocated */
}

static int fz_opened(int fd)
{
	if (fd >= 0) {
		if (fz_nfds == FDS)
			abort();
		fz_fds[fz_nfds++] = fd;
	}
	return fd;
}

static void fz_forget(int fd)
{
	int i;

	for (i = 0; i < fz_nfds; i++)
		if (fz_fds[i] == fd) {
			fz_fds[i] = fz_fds[--fz_nfds];
			return;
		}
	abort();		/* closed twice, or never opened */
}

static int fz_close(int fd)
{
	fz_forget(fd);
	return close(fd);
}

static DIR *fz_fdopendir(int fd)
{
	fz_dir = fdopendir(fd);
	return fz_dir;
}

static int fz_closedir(DIR *dir)
{
	fz_forget(dirfd(dir));
	fz_dir = NULL;
	return closedir(dir);
}

static void fz_end(void)
{
	while (fz_nheld != 0)
		free(fz_held[--fz_nheld]);
	if (fz_dir != NULL)
		(void)fz_closedir(fz_dir);
	while (fz_nfds != 0)
		(void)close(fz_fds[--fz_nfds]);
}

static const char *fz_root, *fz_keys;
static int fz_good;

#define SDV_OTA_ROOT fz_root
#define SDV_OTA_KEYS fz_keys
#define malloc fz_malloc
#define free fz_free
#define open(...) fz_opened(open(__VA_ARGS__))
#define openat(...) fz_opened(openat(__VA_ARGS__))
#define dup(fd) fz_opened(dup(fd))
#define close fz_close
#define fdopendir fz_fdopendir
#define closedir fz_closedir
#define exit fz_exit
#define fprintf(...) ((void)0)
#define printf(...) ((void)0)
#define fputs(text, stream) (0)
#define main sdv_ota_verify_main
#include "../ota/pi5/sdv_ota_verify.c"
#undef free
#undef close

int ED25519_verify(const uint8_t *message, size_t message_len, const uint8_t signature[64], const uint8_t public_key[32])
{
	(void)message;
	(void)message_len;
	(void)signature;
	(void)public_key;
	return fz_good;
}

/* The command, or what it did until it refused. */
#define RUN(command)                        \
	do {                                \
		if (setjmp(fz_back) == 0) { \
			command;            \
		}                           \
		fz_end();                   \
	} while (0)

static void fz_take_record(void)
{
	struct accepted a;
	char text[ACCEPTED_MAX];
	int k;

	read_accepted(open_root(), &a);
	format_accepted(&a, text);
	for (k = 0; k < 2; k++)
		if (strlen(text) >= sizeof text || a.sequence[k] > 9999999999999999ull)
			abort();
}

static void fz_take_slot(void)
{
	struct claim c;

	verify_slot("a", "fingerprint/of/the/build", 1, &c);
	if (!fz_good)
		abort();	/* taken under a signature that is not good */
}

void fz_accepted_files(const char *root, const char *keys);
void fz_accepted_slot(const char *root, const char *keys, int good);

void fz_accepted_files(const char *root, const char *keys)
{
	char slot[2];

	fz_root = root;
	fz_keys = keys;
	RUN(fz_take_record());
	RUN((void)read_pending(open_root(), slot));
	RUN((void)read_slot_link(open_root(), "current", slot));
	RUN((void)cmd_accepted());
	RUN((void)cmd_rollback());
}

void fz_accepted_slot(const char *root, const char *keys, int good)
{
	char current[160];
	struct stat st;

	fz_root = root;
	fz_keys = keys;
	fz_good = good;
	RUN(fz_take_slot());
	RUN((void)cmd_activate("a", "fingerprint/of/the/build", "2026-12-26T00:00:00Z"));
	(void)snprintf(current, sizeof current, "%s/current", root);
	if (!good && lstat(current, &st) == 0)
		abort();	/* and nothing is started that way */
	RUN((void)cmd_confirm());
}

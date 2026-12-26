/*
 * ota_verify.c -- the Pi 5 verifier's two readers as functions, for fz_ota.cpp (sdv/fuzz).
 *
 * The verifier is one program that ends at a refusal. Its source is taken here as it is, with exit() made a jump back and
 * its line on stderr dropped. A refusal leaves its buffers behind, as on the device where the process ends; what it allocates is
 * freed here at the next call.
 */
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>

static jmp_buf fz_back;
static void fz_exit(int code) __attribute__((noreturn));
static void fz_exit(int code)
{
	longjmp(fz_back, code == 0 ? 3 : code);
}

static void *fz_held[8];
static unsigned fz_nheld;
static void *fz_malloc(size_t n)
{
	void *p = fz_nheld < sizeof fz_held / sizeof fz_held[0] ? malloc(n) : NULL;

	if (p != NULL)
		fz_held[fz_nheld++] = p;
	return p;
}

static void fz_free_held(void)
{
	while (fz_nheld != 0)
		free(fz_held[--fz_nheld]);
}

#define malloc fz_malloc
#define exit fz_exit
#define fprintf(...) ((void)0)
#define main sdv_ota_verify_main
#include "../ota/pi5/sdv_ota_verify.c"

int fz_device_statement(const uint8_t *data, size_t len);
int fz_device_list(char *text, size_t len, char *run, size_t room);

/* 1 when the verifier takes the statement's bytes, 0 when it refuses them. */
int fz_device_statement(const uint8_t *data, size_t len)
{
	static struct top t;

	fz_free_held();
	if (setjmp(fz_back) != 0)
		return 0;
	memset(&t, 0, sizeof t);
	parse_statement(data, len, &t);
	return 1;
}

/* 1 when it takes the list, whose run identity is then in run; text has len bytes and a NUL after them. */
int fz_device_list(char *text, size_t len, char *run, size_t room)
{
	static struct list l;

	fz_free_held();
	if (setjmp(fz_back) != 0)
		return 0;
	memset(&l, 0, sizeof l);
	parse_list(text, len, &l);
	snprintf(run, room, "%s", l.run);
	return 1;
}

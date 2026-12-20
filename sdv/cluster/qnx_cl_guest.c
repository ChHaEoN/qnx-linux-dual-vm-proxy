/*
 * qnx_cl_guest.c -- qnx-cluster-guest's QNX back end: the shared-memory factory and main (sdv/cluster).
 *
 * The one file of the guest that is QNX's alone. It hands cl_guest_main (cl_guest.c, which cl_guest.h describes) the
 * region, every address and the feed's port 7190 for the feed socket, the link's port 7192 for the UDP form, and the
 * frame period. The region, on the shmem form only:
 *
 *   factory  the guest's vdev shmem at FACTORY_PADDR (its .qvmconf: loc 0x1c050000), mapped by mmap_device_memory,
 *            uncached; its signature checked against GUEST_SHM_SIGNATURE; the region's name (CL_GUEST_REGION) and the
 *            flags written, then guest_shm_create with CL_GUEST_REGION_PAGES (the size is in the factory's pages); its
 *            status checked against GSS_OK.
 *   region   the physical address the factory then gives, mapped by mmap_device_memory, cached; its data is taken to
 *            begin one page after it, past the region's control page. The form has run on the Raspberry Pi 4 under the
 *            QNX Hypervisor, functionally, with the host drawing the records; the caching was not checked apart from
 *            that.
 *   size     the size handed to cl_guest_main is the size asked for, not read back. So the rule that a region smaller
 *            than CL_LINK_SHM_BYTES exits 1 is held on Linux by the tests and here by CL_GUEST_REGION_PAGES alone.
 *            What the guest sees of a region of another size, made first by a host, is not checked, and a host's
 *            create size has to agree with CL_GUEST_REGION_PAGES.
 *
 * The names are qvm/guest_shm.h's, included from the SDP at build time and never copied here. The mapping is kept for
 * the process's life. Built only by qcc (guest.mk's qnx-cluster-guest target: -lsocket -lm), so the binary is
 * QNX-derived and is never committed. Nothing of the safety monitor is used, and nothing is drawn.
 */
#define _QNX_SOURCE

#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>

/* asm is a GNU keyword, which -std=c99 leaves out. */
#define asm __asm__
#include <qvm/guest_shm.h>
#undef asm

#include "cl_feed.h"
#include "cl_guest.h"
#include "cl_link.h"

#define FACTORY_PADDR 0x1c050000u	/* the guest's vdev shmem location */
#define FACTORY_PAGE 4096u		/* the factory's page: its size unit, and the region's control page */

static int fail(const char *what)
{
	fprintf(stderr, "qnx-cluster-guest: %s\n", what);
	return -1;
}

static int open_region(const char *name, void **data, size_t *bytes)
{
	volatile struct guest_shm_factory *f;
	size_t i, n = strlen(name);
	uint64_t paddr;
	unsigned char *base;

	if (n >= GUEST_SHM_MAX_NAME)
		return fail("the region's name is too long for the factory");
	f = mmap_device_memory(NULL, FACTORY_PAGE, PROT_READ | PROT_WRITE | PROT_NOCACHE, 0, FACTORY_PADDR);
	if (f == MAP_FAILED)
		return fail("the shared-memory factory cannot be mapped");
	if (f->signature != GUEST_SHM_SIGNATURE)
		return fail("no shared-memory factory at its address");
	for (i = 0; i <= n; i++)
		f->name[i] = name[i];
	f->flags = GUEST_SHM_USR_RD | GUEST_SHM_USR_WR | GUEST_SHM_GRP_RD | GUEST_SHM_OTH_RD;
	guest_shm_create(f, CL_GUEST_REGION_PAGES);
	if (f->status != GSS_OK)
		return fail("the region cannot be created");
	paddr = f->shmem;
	base = mmap_device_memory(NULL, (CL_GUEST_REGION_PAGES + 1) * (size_t)FACTORY_PAGE, PROT_READ | PROT_WRITE, 0,
				  paddr);
	if (base == MAP_FAILED)
		return fail("the region cannot be mapped");
	*data = base + FACTORY_PAGE;
	*bytes = CL_GUEST_REGION_PAGES * (size_t)FACTORY_PAGE;
	return 0;
}

int main(int argc, char **argv)
{
	cl_guest_platform p;

	p.open_region = open_region;
	p.feed_addr = INADDR_ANY;
	p.feed_port = CL_FEED_PORT;
	p.link_port = CL_LINK_PORT;
	p.period_ms = CL_GUEST_PERIOD_MS;
	return cl_guest_main(argc, argv, &p);
}

/*
 * sdv_ota_verify.c -- the Pi 5's OTA verifier and slot switch: a vendor binary, /vendor/bin/sdv-ota-verify
 * (sdv/ota/pi5). Built in the AOSP tree by Android.bp beside this file, against BoringSSL (AOSP's
 * external/boringssl): ED25519_verify and SHA256 only. The tests build it with gcc against a test-only shim onto
 * OpenSSL 3 (tests/fixtures/ota-pi5/boringssl_shim.c), with SDV_OTA_ROOT and SDV_OTA_KEYS set to temporary
 * directories.
 *
 *   sdv-ota-verify verify SLOT FINGERPRINT     SLOT a or b, in /data/vendor/sdv-ota/SLOT
 *   sdv-ota-verify activate SLOT FINGERPRINT NOW   NOW the Orin's checked time, YYYY-MM-DDTHH:MM:SSZ
 *   sdv-ota-verify accepted
 *   sdv-ota-verify confirm
 *   sdv-ota-verify rollback
 *
 * verify, first refusal wins:
 *   1. statement.json (at most 64 KiB) and statement.sig (64 bytes) verify under the key of the statement's own kind:
 *      the test key verifies test statements only, the release key the rest only. The keys are
 *      /vendor/etc/sdv-ota/test-ed25519.der and release-ed25519.der, each the 44-byte SubjectPublicKeyInfo DER
 *      (release.py's ED25519_SPKI_PREFIX and the 32 key bytes), so no PEM is read; a key file that is absent verifies
 *      nothing, one of another form refuses. The statement is read only after its signature passed, and only in
 *      canonical form (keys sorted, no white space, ASCII, release.py's canonical()); any other shape is refused. It
 *      must say "statement":"sdv-ota-release/1" and hold "companions", a list of sha256 digests. verify reads neither
 *      `sequence` nor `not_after`: the launcher runs it at every start, and a payload that was accepted must go on
 *      running when its statement lapses, and `previous` must stay a way back. activate reads both.
 *   2. payload.lst's sha256 is one of the statement's companions, and the list is in its format (pi5_payload.py).
 *   3. each listed file is a regular file (no link) of at most 1 MiB whose sha256 is the list's, and the slot holds no
 *      file the list does not name (beside statement.json, statement.sig and payload.lst).
 *   4. FINGERPRINT starts with the list's prefix.
 *   Then it prints the list's vhal rows, one per line.
 * activate runs verify itself first (an earlier pass is never assumed), then the order and the expiry: a statement whose
 *   sequence is below the highest accepted one of its kind is refused, so is another statement of that same sequence, and
 *   so is one whose not_after is not after NOW. NOW is the caller's: this board's own clock is set once per start or not at
 *   all, so it is not read. It refuses while `pending` exists and for the current slot. Then, each step followed by an fsync of the directory: a stale `trial` is removed; `previous` is
 *   pointed at the old target of `current` (with no old target, a `previous` naming SLOT is removed); `pending` is
 *   written (naming SLOT); `current` is pointed at SLOT. Each link and `pending` by rename(2) of a new name over the old.
 * confirm (nothing pending, or a pending slot that is not current, is refused) verifies the slot's statement again and
 *   writes its sequence and sha256 into `accepted`, then removes `trial`, then `pending`. A power cut after `accepted`
 *   leaves the trial pending: the launcher rolls it back, an older statement stays refused and this one can be pushed again.
 * accepted prints the file `accepted`: per kind with one, `release` or `test`, the sequence, the sha256 of statement.json.
 *   No file is no line: a first run, or /data was wiped, or somebody removed it. This board cannot tell which; the Orin
 *   keeps what it saw accepted and compares (ota_pi5.py). An `accepted` of another form refuses, never reads as none.
 * rollback, when `current` names the pending slot, points `current` at `previous`'s slot (removes it when `previous` is
 *   absent or names the pending slot); a `current` that names another slot is left as it is (activate stopped before
 *   it switched `current`). Then it removes `trial` and `pending`. With nothing pending it removes a stray `trial` only.
 * Each refusal is one line on stderr ("sdv-ota-verify: " and lower-case words, never the fingerprint) and exit 1;
 * usage exit 2.
 *
 * Does not demonstrate: a secure boot or a hardware root of trust (the keys are files on the vendor image), any order
 * or expiry against a root shell (it can write `accepted`, the links and the slots by hand and name any NOW), that the files are unchanged between verify and the launcher's start of them, or a slot
 * verified or switched on the Pi 5 or the AVD (there the binary is in the vendor image and loads).
 */
#define _POSIX_C_SOURCE 200809L

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <openssl/sha.h>
#if defined(OPENSSL_IS_BORINGSSL)
#include <openssl/curve25519.h>
#else
/* The test build: tests/fixtures/ota-pi5/boringssl_shim.c gives BoringSSL's call onto OpenSSL 3. */
int ED25519_verify(const uint8_t *message, size_t message_len, const uint8_t signature[64], const uint8_t public_key[32]);
#endif

#ifndef SDV_OTA_ROOT
#define SDV_OTA_ROOT "/data/vendor/sdv-ota"
#endif
#ifndef SDV_OTA_KEYS
#define SDV_OTA_KEYS "/vendor/etc/sdv-ota"
#endif

#define STATEMENT_MAX (64 * 1024)
#define LIST_MAX (64 * 1024)
#define FILE_MAX (1024 * 1024)
#define FILES_MAX 16
#define NAME_LEN_MAX 64
#define PREFIX_LEN_MAX 128
#define SIG_LEN 64
#define DER_LEN 44
#define DEPTH_MAX 16
#define COMPANIONS_MAX 64
#define FORMAT "sdv-pi5-payload/1"
#define STATEMENT_ID "sdv-ota-release/1"
#define SEQ_DIGITS_MAX 16 /* release.schema.json's bound, 2^53-1, has 16 digits */
#define TIME_LEN 20
#define ACCEPTED_MAX 256

static const uint8_t SPKI_PREFIX[12] = {0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00};
static const char *const RESERVED[] = {"payload.lst", "statement.json", "statement.sig"};

static void refuse(const char *why)
{
    fprintf(stderr, "sdv-ota-verify: %s\n", why);
    exit(1);
}

static void usage(void)
{
    fputs("usage: sdv-ota-verify verify SLOT FINGERPRINT | activate SLOT FINGERPRINT NOW | accepted | confirm |"
          " rollback (SLOT a or b, NOW YYYY-MM-DDTHH:MM:SSZ)\n",
          stderr);
    exit(2);
}

/* --- files ------------------------------------------------------------------------------------------------------- */

/* A regular file under dirfd, opened without following a link: its bytes (NUL added after them) and length, or NULL
 * with errno ENOENT when it is absent and `absent_ok`. Anything else refuses, naming `what`. */
static uint8_t *read_at(int dirfd, const char *name, size_t max, size_t *len, const char *what, int absent_ok)
{
    char why[160];
    int fd = openat(dirfd, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) {
        if (absent_ok && errno == ENOENT)
            return NULL;
        snprintf(why, sizeof why, "the %s cannot be opened as a regular file", what);
        refuse(why);
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        snprintf(why, sizeof why, "the %s is not a regular file", what);
        refuse(why);
    }
    uint8_t *buf = malloc(max + 2);
    if (buf == NULL)
        refuse("out of memory");
    size_t n = 0;
    while (n <= max) {
        ssize_t r = read(fd, buf + n, max + 1 - n);
        if (r < 0) {
            if (errno == EINTR)
                continue;
            snprintf(why, sizeof why, "the %s cannot be read", what);
            refuse(why);
        }
        if (r == 0)
            break;
        n += (size_t)r;
    }
    close(fd);
    if (n > max) {
        snprintf(why, sizeof why, "the %s is over %zu bytes", what, max);
        refuse(why);
    }
    buf[n] = 0;
    *len = n;
    return buf;
}

static int hexlow(int c)
{
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
}

static void sha256_hex(const uint8_t *data, size_t len, char out[65])
{
    uint8_t md[SHA256_DIGEST_LENGTH];
    SHA256(data, len, md);
    for (int i = 0; i < SHA256_DIGEST_LENGTH; i++)
        snprintf(out + 2 * i, 3, "%02x", md[i]);
}

/* The key's 32 bytes from KEYS/name; 0 when the file is absent (that kind never verifies), 1 when read. */
static int read_key(int keysfd, const char *name, uint8_t key[32])
{
    if (keysfd < 0)
        return 0;
    size_t len;
    uint8_t *der = read_at(keysfd, name, DER_LEN, &len, "key file", 1);
    if (der == NULL)
        return 0;
    if (len != DER_LEN || memcmp(der, SPKI_PREFIX, sizeof SPKI_PREFIX) != 0)
        refuse("a key file is not a 44 byte ed25519 key in der");
    memcpy(key, der + sizeof SPKI_PREFIX, 32);
    free(der);
    return 1;
}

/* --- the canonical statement --------------------------------------------------------------------------------------- */

struct cur {
    const uint8_t *p, *end;
};

struct top {
    int statement_ok, has_test, has_companions;
    size_t ncomp;
    const uint8_t *comp[COMPANIONS_MAX]; /* each the 64 hex after "sha256:" */
    unsigned long long sequence;         /* 0: none in its form */
    const uint8_t *not_after;            /* its TIME_LEN bytes; NULL: none in its form */
};

/* YYYY-MM-DDTHH:MM:SSZ by its shape: two of them compare as text. */
static int time_shape(const uint8_t *s, size_t n)
{
    static const char shape[] = "dddd-dd-ddTdd:dd:ddZ";
    if (n != TIME_LEN)
        return 0;
    for (size_t i = 0; i < TIME_LEN; i++)
        if (shape[i] == 'd' ? !(s[i] >= '0' && s[i] <= '9') : s[i] != (uint8_t)shape[i])
            return 0;
    return 1;
}

static int jvalue(struct cur *c, int depth, struct top *t, const uint8_t *key, size_t keylen);

/* A string as release.py's canonical() writes it (json.dumps, ensure_ascii): printable ASCII but '"' and '\', the
 * short escapes, and \u with lower-case hex for what has no short form and is not printable ASCII. */
static int jstring(struct cur *c, const uint8_t **s, size_t *n, int *escaped)
{
    if (c->p >= c->end || *c->p != '"')
        return -1;
    c->p++;
    const uint8_t *start = c->p;
    *escaped = 0;
    while (c->p < c->end) {
        uint8_t ch = *c->p;
        if (ch == '"') {
            *s = start;
            *n = (size_t)(c->p - start);
            c->p++;
            return 0;
        }
        if (ch == '\\') {
            *escaped = 1;
            if (c->end - c->p < 2)
                return -1;
            uint8_t e = c->p[1];
            if (e == '"' || e == '\\' || e == 'n' || e == 'r' || e == 't' || e == 'b' || e == 'f') {
                c->p += 2;
                continue;
            }
            if (e != 'u' || c->end - c->p < 6)
                return -1;
            unsigned v = 0;
            for (int i = 2; i < 6; i++) {
                int h = c->p[i];
                if (!hexlow(h))
                    return -1;
                v = v * 16 + (unsigned)(h <= '9' ? h - '0' : h - 'a' + 10);
            }
            if ((v >= 0x20 && v < 0x7f) || v == '\n' || v == '\r' || v == '\t' || v == '\b' || v == '\f')
                return -1;
            c->p += 6;
            continue;
        }
        if (ch < 0x20 || ch > 0x7e)
            return -1;
        c->p++;
    }
    return -1;
}

/* An integer: no float, no leading zero, no -0. */
static int jnumber(struct cur *c)
{
    if (*c->p == '-') {
        c->p++;
        if (c->p >= c->end || *c->p == '0')
            return -1;
    }
    if (c->p >= c->end)
        return -1;
    if (*c->p == '0') {
        c->p++;
    } else if (*c->p >= '1' && *c->p <= '9') {
        while (c->p < c->end && *c->p >= '0' && *c->p <= '9')
            c->p++;
    } else {
        return -1;
    }
    if (c->p < c->end && (*c->p == '.' || *c->p == 'e' || *c->p == 'E' || (*c->p >= '0' && *c->p <= '9')))
        return -1;
    return 0;
}

static int jliteral(struct cur *c, const char *word)
{
    size_t n = strlen(word);
    if ((size_t)(c->end - c->p) < n || memcmp(c->p, word, n) != 0)
        return -1;
    c->p += n;
    return 0;
}

static int jarray(struct cur *c, int depth, struct top *t)
{
    c->p++;
    if (c->p < c->end && *c->p == ']') {
        c->p++;
        return 0;
    }
    for (;;) {
        if (jvalue(c, depth + 1, t, NULL, 0) != 0)
            return -1;
        if (c->p >= c->end)
            return -1;
        if (*c->p == ']') {
            c->p++;
            return 0;
        }
        if (*c->p != ',')
            return -1;
        c->p++;
    }
}

static int keyis(const uint8_t *key, size_t keylen, const char *name)
{
    return key != NULL && keylen == strlen(name) && memcmp(key, name, keylen) == 0;
}

/* An object, its keys strictly ascending with no escape. `t` is set for the top object only: its known keys are read. */
static int jobject(struct cur *c, int depth, struct top *t)
{
    const uint8_t *prev = NULL;
    size_t prevlen = 0;
    c->p++;
    if (c->p < c->end && *c->p == '}') {
        c->p++;
        return 0;
    }
    for (;;) {
        const uint8_t *k;
        size_t klen;
        int esc;
        if (jstring(c, &k, &klen, &esc) != 0 || esc)
            return -1;
        if (prev != NULL) {
            size_t m = prevlen < klen ? prevlen : klen;
            int cmp = memcmp(prev, k, m);
            if (cmp > 0 || (cmp == 0 && prevlen >= klen))
                return -1;
        }
        prev = k;
        prevlen = klen;
        if (c->p >= c->end || *c->p != ':')
            return -1;
        c->p++;
        if (jvalue(c, depth + 1, t, depth == 0 ? k : NULL, klen) != 0)
            return -1;
        if (c->p >= c->end)
            return -1;
        if (*c->p == '}') {
            c->p++;
            return 0;
        }
        if (*c->p != ',')
            return -1;
        c->p++;
    }
}

static int jcompanions(struct cur *c, struct top *t)
{
    if (c->p >= c->end || *c->p != '[')
        return -1;
    c->p++;
    t->has_companions = 1;
    if (c->p < c->end && *c->p == ']') {
        c->p++;
        return 0;
    }
    for (;;) {
        const uint8_t *s;
        size_t n;
        int esc;
        if (jstring(c, &s, &n, &esc) != 0 || esc || n != 71 || memcmp(s, "sha256:", 7) != 0)
            return -1;
        for (size_t i = 7; i < 71; i++)
            if (!hexlow(s[i]))
                return -1;
        if (t->ncomp >= COMPANIONS_MAX)
            return -1;
        t->comp[t->ncomp++] = s + 7;
        if (c->p >= c->end)
            return -1;
        if (*c->p == ']') {
            c->p++;
            return 0;
        }
        if (*c->p != ',')
            return -1;
        c->p++;
    }
}

static int jvalue(struct cur *c, int depth, struct top *t, const uint8_t *key, size_t keylen)
{
    if (depth > DEPTH_MAX || c->p >= c->end)
        return -1;
    if (keyis(key, keylen, "statement")) {
        const uint8_t *s;
        size_t n;
        int esc;
        if (jstring(c, &s, &n, &esc) != 0 || esc || n != strlen(STATEMENT_ID) || memcmp(s, STATEMENT_ID, n) != 0)
            return -1;
        t->statement_ok = 1;
        return 0;
    }
    if (keyis(key, keylen, "test")) {
        t->has_test = 1;
        return jliteral(c, "true");
    }
    if (keyis(key, keylen, "companions"))
        return jcompanions(c, t);
    if (keyis(key, keylen, "sequence") && *c->p >= '1' && *c->p <= '9') {
        const uint8_t *s = c->p;
        if (jnumber(c) != 0)
            return -1;
        if (c->p - s <= SEQ_DIGITS_MAX)
            for (; s < c->p; s++)
                t->sequence = t->sequence * 10 + (unsigned)(*s - '0');
        return 0;
    }
    if (keyis(key, keylen, "not_after") && *c->p == '"') {
        const uint8_t *s;
        size_t n;
        int esc;
        if (jstring(c, &s, &n, &esc) != 0)
            return -1;
        if (time_shape(s, n))
            t->not_after = s;
        return 0;
    }
    switch (*c->p) {
    case '{':
        return jobject(c, depth, NULL);
    case '[':
        return jarray(c, depth, NULL);
    case '"': {
        const uint8_t *s;
        size_t n;
        int esc;
        return jstring(c, &s, &n, &esc);
    }
    case 't':
        return jliteral(c, "true");
    case 'f':
        return jliteral(c, "false");
    case 'n':
        return jliteral(c, "null");
    default:
        return jnumber(c);
    }
}

static void parse_statement(const uint8_t *data, size_t len, struct top *t)
{
    struct cur c = {data, data + len};
    memset(t, 0, sizeof *t);
    if (len == 0 || data[0] != '{' || jobject(&c, 0, t) != 0 || c.p != c.end || !t->statement_ok || !t->has_companions)
        refuse("the statement is not in its canonical form");
}

/* --- payload.lst ----------------------------------------------------------------------------------------------------- */

struct list {
    const char *prefix;
    size_t nvhal, nfiles;
    const char **vhal;                 /* each "0x" and 8 hex, NUL-ended */
    const char *hash[FILES_MAX];       /* 64 hex */
    const char *name[FILES_MAX];
    const char *run;
};

static int name_ok(const char *s)
{
    size_t n = strlen(s);
    if (n == 0 || n > NAME_LEN_MAX || s[0] == '.')
        return 0;
    for (size_t i = 0; i < n; i++) {
        char c = s[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '_' ||
              c == '-'))
            return 0;
    }
    for (size_t i = 0; i < sizeof RESERVED / sizeof RESERVED[0]; i++)
        if (strcmp(s, RESERVED[i]) == 0)
            return 0;
    return 1;
}

/* Splits buf (len bytes, NUL after them) into lines in place and checks the format of pi5_payload.py's parse_list. */
static void parse_list(char *buf, size_t len, struct list *l)
{
    memset(l, 0, sizeof *l);
    if (len == 0 || buf[len - 1] != '\n')
        refuse("payload.lst is outside its format (no final lf)");
    size_t nlines = 0;
    for (size_t i = 0; i < len; i++) {
        unsigned char ch = (unsigned char)buf[i];
        if (ch == '\n')
            nlines++;
        else if (ch < 0x20 || ch > 0x7e)
            refuse("payload.lst is outside its format (not printable ascii and lf)");
    }
    if (nlines < 2)
        refuse("payload.lst is outside its format (fewer than two lines)");
    char **line = malloc(nlines * sizeof *line);
    l->vhal = malloc(nlines * sizeof *l->vhal);
    if (line == NULL || l->vhal == NULL)
        refuse("out of memory");
    char *p = buf;
    for (size_t i = 0; i < nlines; i++) {
        char *nl = strchr(p, '\n');
        *nl = 0;
        line[i] = p;
        p = nl + 1;
    }
    size_t i = 0;
    if (strcmp(line[i++], FORMAT) != 0)
        refuse("payload.lst is outside its format (its first line)");
    if (i >= nlines || strncmp(line[i], "fingerprint ", 12) != 0)
        refuse("payload.lst is outside its format (no fingerprint line)");
    l->prefix = line[i++] + 12;
    size_t plen = strlen(l->prefix);
    if (plen == 0 || plen > PREFIX_LEN_MAX || strchr(l->prefix, ' ') != NULL)
        refuse("payload.lst is outside its format (the fingerprint's prefix)");
    for (; i < nlines && strncmp(line[i], "vhal ", 5) == 0; i++) {
        const char *row = line[i] + 5;
        if (strlen(row) != 10 || row[0] != '0' || row[1] != 'x')
            refuse("payload.lst is outside its format (a vhal row)");
        for (int k = 2; k < 10; k++)
            if (!hexlow(row[k]))
                refuse("payload.lst is outside its format (a vhal row)");
        if (l->nvhal > 0 && strcmp(row, l->vhal[l->nvhal - 1]) <= 0)
            refuse("payload.lst is outside its format (the vhal rows are not ascending)");
        l->vhal[l->nvhal++] = row;
    }
    for (; i < nlines && strncmp(line[i], "file ", 5) == 0; i++) {
        char *h = line[i] + 5;
        if (strlen(h) < 66 || h[64] != ' ')
            refuse("payload.lst is outside its format (a file line)");
        for (int k = 0; k < 64; k++)
            if (!hexlow(h[k]))
                refuse("payload.lst is outside its format (a file line)");
        h[64] = 0;
        const char *name = h + 65;
        if (!name_ok(name))
            refuse("payload.lst is outside its format (a file's name)");
        if (l->nfiles > 0 && strcmp(name, l->name[l->nfiles - 1]) <= 0)
            refuse("payload.lst is outside its format (the file names are not ascending)");
        if (l->nfiles >= FILES_MAX)
            refuse("payload.lst names more than 16 files");
        l->hash[l->nfiles] = h;
        l->name[l->nfiles++] = name;
    }
    if (l->nfiles == 0)
        refuse("payload.lst is outside its format (no file line)");
    if (i != nlines - 1 || strncmp(line[i], "run ", 4) != 0)
        refuse("payload.lst is outside its format (no one run line at its end)");
    l->run = line[i] + 4;
    for (size_t k = 0; k < l->nfiles; k++)
        if (strcmp(l->run, l->name[k]) == 0)
            return;
    refuse("payload.lst is outside its format (the run line names no listed file)");
}

/* --- the commands ---------------------------------------------------------------------------------------------------- */

static int open_root(void)
{
    int fd = open(SDV_OTA_ROOT, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0)
        refuse("the slot root cannot be opened");
    return fd;
}

/* What a verified statement says of its order and its time. */
struct claim {
    int test;
    unsigned long long sequence; /* 0: none in its form */
    char sha[65];
    char not_after[TIME_LEN + 1]; /* "": none in its form */
};

static int open_slot(int rootfd, const char *slot)
{
    int slotfd = openat(rootfd, slot, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (slotfd < 0)
        refuse("the slot cannot be opened as a directory");
    return slotfd;
}

/* The slot's statement: the signature under the key of its own kind, then its canonical form. The bytes, which `t` points
 * into, are the caller's to free. */
static uint8_t *verify_statement(int slotfd, struct top *t, struct claim *claim)
{
    size_t stlen, siglen;
    uint8_t *st = read_at(slotfd, "statement.json", STATEMENT_MAX, &stlen, "statement", 0);
    uint8_t *sig = read_at(slotfd, "statement.sig", SIG_LEN, &siglen, "signature", 0);
    if (siglen != SIG_LEN)
        refuse("the signature is not 64 bytes");
    int keysfd = open(SDV_OTA_KEYS, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    uint8_t test_key[32], release_key[32];
    int have_test = read_key(keysfd, "test-ed25519.der", test_key);
    int have_release = read_key(keysfd, "release-ed25519.der", release_key);
    int under_test = have_test && ED25519_verify(st, stlen, sig, test_key) == 1;
    int under_release = !under_test && have_release && ED25519_verify(st, stlen, sig, release_key) == 1;
    if (!under_test && !under_release)
        refuse("the signature verifies under neither key");
    parse_statement(st, stlen, t);
    if (under_test && !t->has_test)
        refuse("a release statement under the test key");
    if (under_release && t->has_test)
        refuse("a test statement under the release key");
    memset(claim, 0, sizeof *claim);
    claim->test = t->has_test;
    claim->sequence = t->sequence;
    sha256_hex(st, stlen, claim->sha);
    if (t->not_after != NULL)
        memcpy(claim->not_after, t->not_after, TIME_LEN);
    if (keysfd >= 0)
        close(keysfd);
    free(sig);
    return st;
}

static void verify_slot(const char *slot, const char *fp, int print, struct claim *claim)
{
    int rootfd = open_root();
    int slotfd = open_slot(rootfd, slot);
    struct top t;

    /* 1. the statement */
    uint8_t *st = verify_statement(slotfd, &t, claim);

    /* 2. payload.lst is a companion, and in its format */
    size_t lstlen;
    uint8_t *lst = read_at(slotfd, "payload.lst", LIST_MAX, &lstlen, "payload.lst", 0);
    char hex[65];
    sha256_hex(lst, lstlen, hex);
    int companion = 0;
    for (size_t i = 0; i < t.ncomp; i++)
        if (memcmp(t.comp[i], hex, 64) == 0)
            companion = 1;
    if (!companion)
        refuse("payload.lst's sha256 is none of the statement's companions");
    struct list l;
    parse_list((char *)lst, lstlen, &l);

    /* 3. no unlisted file, and every listed one of its sha256 */
    int dupfd = dup(slotfd);
    DIR *dir = dupfd < 0 ? NULL : fdopendir(dupfd);
    if (dir == NULL)
        refuse("the slot cannot be listed");
    struct dirent *e;
    while ((e = readdir(dir)) != NULL) {
        const char *n = e->d_name;
        if (strcmp(n, ".") == 0 || strcmp(n, "..") == 0)
            continue;
        int known = strcmp(n, "statement.json") == 0 || strcmp(n, "statement.sig") == 0 || strcmp(n, "payload.lst") == 0;
        for (size_t i = 0; !known && i < l.nfiles; i++)
            known = strcmp(n, l.name[i]) == 0;
        if (!known)
            refuse("the slot holds an unlisted file");
    }
    closedir(dir);
    for (size_t i = 0; i < l.nfiles; i++) {
        size_t flen;
        uint8_t *body = read_at(slotfd, l.name[i], FILE_MAX, &flen, "listed file", 0);
        sha256_hex(body, flen, hex);
        if (strcmp(hex, l.hash[i]) != 0)
            refuse("a listed file's sha256 is not the list's");
        free(body);
    }

    /* 4. the fingerprint starts with the list's prefix */
    size_t plen = strlen(l.prefix);
    if (strlen(fp) < plen || strncmp(fp, l.prefix, plen) != 0)
        refuse("the fingerprint does not start with the payload's prefix");

    if (print) {
        for (size_t i = 0; i < l.nvhal; i++)
            printf("%s\n", l.vhal[i]);
        if (fflush(stdout) != 0)
            refuse("the rows cannot be written");
    }
    close(slotfd);
    close(rootfd);
    free(st);
}

/* The slot a link names: 1 with `out` set, 0 when the link is absent; a link naming no slot refuses. */
static int read_slot_link(int rootfd, const char *name, char out[2])
{
    char buf[16];
    ssize_t n = readlinkat(rootfd, name, buf, sizeof buf);
    if (n < 0) {
        if (errno == ENOENT)
            return 0;
        refuse("a link of the slot root cannot be read");
    }
    if (n != 1 || (buf[0] != 'a' && buf[0] != 'b'))
        refuse("a link of the slot root names no slot");
    out[0] = buf[0];
    out[1] = 0;
    return 1;
}

static void unlink_if(int rootfd, const char *name)
{
    if (unlinkat(rootfd, name, 0) != 0 && errno != ENOENT)
        refuse("a file of the slot root cannot be removed");
}

/* `name` made to point at `target` by rename(2) of a new symbolic link over it: never absent in between. */
static void switch_link(int rootfd, const char *name, const char *target)
{
    char tmp[32];
    snprintf(tmp, sizeof tmp, ".%s.tmp", name);
    unlink_if(rootfd, tmp);
    if (symlinkat(target, rootfd, tmp) != 0)
        refuse("a new link cannot be made");
    if (renameat(rootfd, tmp, rootfd, name) != 0)
        refuse("a link cannot be switched by rename");
}

/* The slot `pending` names: 1 with `out` set, 0 when it is absent; any other content refuses. */
static int read_pending(int rootfd, char out[2])
{
    size_t len;
    uint8_t *b = read_at(rootfd, "pending", 2, &len, "pending file", 1);
    if (b == NULL)
        return 0;
    if (len != 2 || (b[0] != 'a' && b[0] != 'b') || b[1] != '\n')
        refuse("pending names no slot");
    out[0] = (char)b[0];
    out[1] = 0;
    free(b);
    return 1;
}

/* `name` written whole: a new file, synced, then renamed over the old one. */
static void write_root_file(int rootfd, const char *name, const char *text)
{
    char tmp[32], why[64];
    snprintf(tmp, sizeof tmp, ".%s.tmp", name);
    unlink_if(rootfd, tmp);
    int fd = openat(rootfd, tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    size_t len = strlen(text);
    if (fd < 0 || write(fd, text, len) != (ssize_t)len || fsync(fd) != 0) {
        snprintf(why, sizeof why, "%s cannot be written", name);
        refuse(why);
    }
    close(fd);
    if (renameat(rootfd, tmp, rootfd, name) != 0) {
        snprintf(why, sizeof why, "%s cannot be renamed into place", name);
        refuse(why);
    }
}

/* --- the highest accepted statements ----------------------------------------------------------------------------------- */

static const char *const KINDS[2] = {"release", "test"};

struct accepted {
    unsigned long long sequence[2]; /* by KINDS; 0: none */
    char sha[2][65];
};

/* The file `accepted`: at most one line per kind, in KINDS' order, "KIND SEQUENCE SHA256\n". Absent is none; any other form
 * refuses. */
static void read_accepted(int rootfd, struct accepted *a)
{
    static const char why[] = "accepted is not in its form";
    memset(a, 0, sizeof *a);
    size_t len;
    uint8_t *buf = read_at(rootfd, "accepted", ACCEPTED_MAX, &len, "accepted file", 1);
    if (buf == NULL)
        return;
    const char *p = (const char *)buf, *end = p + len;
    if (len == 0)
        refuse(why);
    for (int k = 0; k < 2; k++) {
        size_t n = strlen(KINDS[k]);
        if ((size_t)(end - p) <= n || memcmp(p, KINDS[k], n) != 0 || p[n] != ' ')
            continue;
        p += n + 1;
        if (*p == '0')
            refuse(why);
        const char *digits = p;
        while (*p >= '0' && *p <= '9' && p - digits < SEQ_DIGITS_MAX)
            a->sequence[k] = a->sequence[k] * 10 + (unsigned)(*p++ - '0');
        if (a->sequence[k] == 0 || end - p < 66 || p[0] != ' ' || p[65] != '\n')
            refuse(why);
        for (int i = 1; i <= 64; i++)
            if (!hexlow((uint8_t)p[i]))
                refuse(why);
        memcpy(a->sha[k], p + 1, 64);
        p += 66;
    }
    if (p != end)
        refuse(why);
    free(buf);
}

/* The order: refused below the highest accepted sequence of the statement's kind, and at it for another statement. */
static void check_order(const struct accepted *a, const struct claim *c)
{
    if (c->sequence == 0)
        refuse("the statement holds no sequence in its form");
    if (c->sequence < a->sequence[c->test])
        refuse("the statement's sequence is below the highest accepted one");
    if (c->sequence == a->sequence[c->test] && strcmp(c->sha, a->sha[c->test]) != 0)
        refuse("the statement's sequence was accepted for another statement");
}

static void format_accepted(const struct accepted *a, char out[ACCEPTED_MAX])
{
    size_t n = 0;
    out[0] = 0;
    for (int k = 0; k < 2; k++)
        if (a->sequence[k] != 0)
            n += (size_t)snprintf(out + n, ACCEPTED_MAX - n, "%s %llu %s\n", KINDS[k], a->sequence[k], a->sha[k]);
}

static void sync_root(int rootfd)
{
    if (fsync(rootfd) != 0)
        refuse("the slot root cannot be synced");
}

/* activate's steps, each made durable before the next: a stale `trial` removed; `previous` pointed at the old target
 * (removed when there is none and it names SLOT); `pending` written; `current` pointed at SLOT. A stop after any step
 * leaves `current` on the old target until `current` itself is switched, and rollback moves `current` only when it names
 * the pending slot, so no stop makes the unconfirmed slot current without a trial. */
static int cmd_activate(const char *slot, const char *fp, const char *now)
{
    struct claim claim;
    struct accepted acc;
    verify_slot(slot, fp, 0, &claim);
    int rootfd = open_root();
    read_accepted(rootfd, &acc);
    check_order(&acc, &claim);
    if (claim.not_after[0] == 0)
        refuse("the statement holds no not_after in its form");
    if (strcmp(claim.not_after, now) <= 0)
        refuse("the statement's not_after has passed");
    char old[2], pend[2], prev[2];
    if (read_pending(rootfd, pend))
        refuse("a trial is pending: it is confirmed or rolled back first");
    int has_old = read_slot_link(rootfd, "current", old);
    if (has_old && old[0] == slot[0])
        refuse("the slot is the current slot");
    unlink_if(rootfd, "trial");
    if (has_old)
        switch_link(rootfd, "previous", old);
    else if (read_slot_link(rootfd, "previous", prev) && prev[0] == slot[0])
        unlink_if(rootfd, "previous");
    sync_root(rootfd);
    char line[3] = {slot[0], '\n', 0};
    write_root_file(rootfd, "pending", line);
    sync_root(rootfd);
    switch_link(rootfd, "current", slot);
    sync_root(rootfd);
    close(rootfd);
    return 0;
}

/* confirm: `accepted` first, so no slot is ever confirmed with its sequence unwritten; then `trial`, `pending` last, so a stop between leaves a pending slot (a fresh trial), never a stale trial. */
static int cmd_confirm(void)
{
    int rootfd = open_root();
    char pend[2], cur[2];
    if (!read_pending(rootfd, pend))
        refuse("nothing is pending");
    if (!read_slot_link(rootfd, "current", cur) || cur[0] != pend[0])
        refuse("the pending slot is not the current slot");
    int slotfd = open_slot(rootfd, pend);
    struct top t;
    struct claim claim;
    struct accepted acc;
    free(verify_statement(slotfd, &t, &claim));
    close(slotfd);
    read_accepted(rootfd, &acc);
    check_order(&acc, &claim);
    if (claim.sequence > acc.sequence[claim.test]) {
        char text[ACCEPTED_MAX];
        acc.sequence[claim.test] = claim.sequence;
        memcpy(acc.sha[claim.test], claim.sha, sizeof claim.sha);
        format_accepted(&acc, text);
        write_root_file(rootfd, "accepted", text);
        sync_root(rootfd);
    }
    unlink_if(rootfd, "trial");
    sync_root(rootfd);
    unlink_if(rootfd, "pending");
    sync_root(rootfd);
    close(rootfd);
    return 0;
}

static int cmd_accepted(void)
{
    char text[ACCEPTED_MAX];
    struct accepted acc;
    int rootfd = open_root();
    read_accepted(rootfd, &acc);
    format_accepted(&acc, text);
    if (fputs(text, stdout) < 0 || fflush(stdout) != 0)
        refuse("accepted cannot be printed");
    close(rootfd);
    return 0;
}

/* rollback undoes an unconfirmed activate only: `current` moves (to `previous`'s slot, or is removed when there is no
 * other) only when it names the pending slot; then `trial` and `pending` go. Nothing pending: only a stray `trial` goes. */
static int cmd_rollback(void)
{
    int rootfd = open_root();
    char pend[2], cur[2], prev[2];
    if (read_pending(rootfd, pend) && read_slot_link(rootfd, "current", cur) && cur[0] == pend[0]) {
        if (read_slot_link(rootfd, "previous", prev) && prev[0] != pend[0])
            switch_link(rootfd, "current", prev);
        else
            unlink_if(rootfd, "current");
        sync_root(rootfd);
    }
    unlink_if(rootfd, "trial");
    sync_root(rootfd);
    unlink_if(rootfd, "pending");
    sync_root(rootfd);
    close(rootfd);
    return 0;
}

static int slot_ok(const char *s)
{
    return (s[0] == 'a' || s[0] == 'b') && s[1] == 0;
}

int main(int argc, char **argv)
{
    if (argc == 4 && strcmp(argv[1], "verify") == 0 && slot_ok(argv[2])) {
        struct claim claim;
        verify_slot(argv[2], argv[3], 1, &claim);
        return 0;
    }
    if (argc == 5 && strcmp(argv[1], "activate") == 0 && slot_ok(argv[2]) &&
        time_shape((const uint8_t *)argv[4], strlen(argv[4])))
        return cmd_activate(argv[2], argv[3], argv[4]);
    if (argc == 2 && strcmp(argv[1], "accepted") == 0)
        return cmd_accepted();
    if (argc == 2 && strcmp(argv[1], "confirm") == 0)
        return cmd_confirm();
    if (argc == 2 && strcmp(argv[1], "rollback") == 0)
        return cmd_rollback();
    usage();
    return 2;
}

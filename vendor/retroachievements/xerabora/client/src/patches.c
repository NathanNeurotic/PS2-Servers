#include "patches.h"

#include <string.h>

#include "log.h"
#include "patch_data.h"
#include "ra_watch.h"

#define PATCH_REC 28

#if PATCH_KINDS > RA_PATCH_KINDS_MAX
#error "more kinds of patch than the wire has bits for"
#endif

static const char *const g_kind_name[PATCH_KINDS] = {
    "Widescreen 16:9", "No interlacing", "480p mode", "60 FPS",
    "50 FPS", "NTSC mode", "No black bars", "Blur and bloom off"};

static const unsigned char *g_file = NULL;
static unsigned int g_recs = 0;

static unsigned int le32(const unsigned char *p)
{
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8) | ((unsigned int)p[2] << 16) |
           ((unsigned int)p[3] << 24);
}

static void put32(unsigned char *p, unsigned int v)
{
    p[0] = (unsigned char)(v & 0xFF);
    p[1] = (unsigned char)((v >> 8) & 0xFF);
    p[2] = (unsigned char)((v >> 16) & 0xFF);
    p[3] = (unsigned char)((v >> 24) & 0xFF);
}

/* Record layout: checksum, serial[12], first entry, count, kind. */
static const unsigned char *rec(unsigned int i)
{
    return g_file + 12 + (size_t)i * PATCH_REC;
}

static const unsigned char *rec_entries(const unsigned char *r)
{
    return g_file + 12 + (size_t)g_recs * PATCH_REC + (size_t)le32(r + 16) * 8;
}

/* Checks the header and every record against the file size. */
static int file_sound(const unsigned char *data, long size)
{
    unsigned int recs, entries, i;

    if (size < 12 || memcmp(data, "XPL1", 4) != 0)
        return 0;
    recs = le32(data + 4);
    entries = le32(data + 8);
    if (recs > 200000 || entries > 2000000)
        return 0;
    if ((long)(12 + (size_t)recs * PATCH_REC + (size_t)entries * 8) != size)
        return 0;

    for (i = 0; i < recs; i++) {
        const unsigned char *r = data + 12 + (size_t)i * PATCH_REC;
        unsigned int first = le32(r + 16), count = le32(r + 20);

        if (count == 0 || count > RA_PATCH_MAX || first > entries || count > entries - first)
            return 0;
        if (le32(r + 24) >= PATCH_KINDS)
            return 0;
    }
    return 1;
}

int patches_load(void)
{
    if (!file_sound(patch_data, (long)patch_data_size)) {
        log_warn("the built-in patch list is damaged; patches are unavailable");
        return 0;
    }
    g_file = patch_data;
    g_recs = le32(patch_data + 4);
    log_info("patch list: %u groups, built in", g_recs);
    return (int)g_recs;
}

const char *patches_kind_name(int kind)
{
    return g_kind_name[kind];
}

/* "SLUS_123.45" -> "SLUS-12345", the form the list uses. */
static void list_serial(const char *serial, char *out, size_t size)
{
    size_t n = 0;

    for (; *serial != '\0' && n + 1 < size; serial++) {
        if (*serial == '.')
            continue;
        out[n++] = *serial == '_' ? '-' : *serial;
    }
    out[n] = '\0';
}

/* Calls each(r, arg) for every record that fits this executable:
   the ones under its serial, or, when there are none, the ones that
   name no serial. Returns how many it called for. */
static int for_game(const char *serial, unsigned int crc, void (*each)(const unsigned char *r, void *arg), void *arg)
{
    char want[16], have[13];
    unsigned int lo = 0, hi = g_recs, i, first;
    int pass, found = 0, other = 0;

    if (g_file == NULL || crc == 0)
        return 0;
    list_serial(serial != NULL ? serial : "", want, sizeof(want));

    /* Records are sorted by checksum: find the first with this one. */
    while (lo < hi) {
        unsigned int mid = lo + (hi - lo) / 2;

        if (le32(rec(mid)) < crc)
            lo = mid + 1;
        else
            hi = mid;
    }
    first = lo;

    for (pass = 0; pass < 2 && found == 0; pass++) {
        for (i = first; i < g_recs && le32(rec(i)) == crc; i++) {
            const unsigned char *r = rec(i);

            memcpy(have, r + 4, 12);
            have[12] = '\0';
            if (pass == 0 ? strcmp(have, want) != 0 : have[0] != '\0') {
                if (have[0] != '\0')
                    other = 1;
                continue;
            }
            each(r, arg);
            found++;
        }
    }

    if (found == 0 && other)
        log_info("patches: checksum %08X is listed under another serial than %s; not used", crc, want);
    return found;
}

static void count_kind(const unsigned char *r, void *arg)
{
    ((int *)arg)[le32(r + 24)] += (int)le32(r + 20);
}

int patches_kinds_for(const char *serial, unsigned int crc, int entries[PATCH_KINDS])
{
    int k, kinds = 0;

    memset(entries, 0, sizeof(int) * PATCH_KINDS);
    for_game(serial, crc, count_kind, entries);
    for (k = 0; k < PATCH_KINDS; k++)
        if (entries[k] > 0)
            kinds++;
    return kinds;
}

struct tail
{
    unsigned char *buf;
    size_t cap;
    int at;
    int count;
    unsigned int want;
    unsigned int took;
};

static void add_record(const unsigned char *r, void *arg)
{
    struct tail *t = arg;
    unsigned int kind = le32(r + 24), n = le32(r + 20);

    if (!((t->want >> kind) & 1))
        return;
    if (t->count + (int)n > RA_PATCH_MAX || (size_t)t->at + (size_t)n * 8 > t->cap) {
        log_warn("patches: %s left out, the list is full", g_kind_name[kind]);
        return;
    }
    /* Stored little endian, which is also the wire order. */
    memcpy(t->buf + t->at, rec_entries(r), (size_t)n * 8);
    t->at += (int)n * 8;
    t->count += (int)n;
    t->took |= 1u << kind;
}

int patches_append(unsigned char *buf, int len, size_t cap, const char *serial, unsigned int crc, unsigned int kinds)
{
    struct tail t = {buf, cap, len + 8, 0, kinds, 0};

    if (kinds == 0 || len <= 0 || (size_t)len + 8 > cap)
        return len;

    for_game(serial, crc, add_record, &t);
    if (t.count == 0)
        return len;

    put32(buf + len, RA_PATCH_MAGIC);
    put32(buf + len + 4, (unsigned int)t.count | (t.took << 16));
    return t.at;
}

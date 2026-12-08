/*
  The watch list: the memory addresses the console-side agent reads every
  frame, and the size limits of the snapshot built from it. See
  PROTOCOL.md for the wire format. Both sides keep a matching copy of
  this file.

  Why a list of addresses rather than fixed offsets: achievement
  addresses differ per game, so the client derives the list from the
  game's achievement set (via rcheevos) and sends it to the console once
  per image.

  Why individual values rather than memory ranges: a real set (NFS
  Underground 2) has 482 addresses spread over 192 KB in tight clusters.
  As contiguous ranges that is ~3152 bytes, three packets per frame; as
  individual values about 1350 bytes, two packets.

  Values in the snapshot follow watch-list order, so addresses are not
  sent over the wire: the client generated the list and knows it.
*/

#ifndef __RA_WATCH_H__
#define __RA_WATCH_H__

#define RA_WATCH_MAGIC   0x4C574152 /* "RAWL" in little-endian */
#define RA_WATCH_VERSION 1

/* Entry ceiling. Most sets need a few hundred entries; a set with
   subsets can need over two thousand. The list does not live inside
   ee_core: the loader places it behind the IOP modules in module
   storage, sized to the set, so this number costs nothing until a set
   uses it. 16 KB at the ceiling. */
#define RA_WATCH_MAX 4096

/* A snapshot is split across several UDP packets. One packet carries
   1472 bytes: 1500 MTU minus 20 IP minus 8 UDP, the limit without
   fragmentation.

   HEADER. Ceiling for the text header built in raudp.c (184 bytes with
   the current field table). raudp measures the real header length in
   ra_head_build() and derives the value bytes per packet from it, so
   this constant only sizes buffers; it must not be smaller than the
   real header, or a snapshot that fits the buffer needs more parts
   than RA_SNAP_PARTS allows and loses its tail. */
#define RA_SNAP_HEAD_BYTES 191

/* Bytes of values in one packet. */
#define RA_SNAP_CHUNK_BYTES (1472 - RA_SNAP_HEAD_BYTES)

/* Packets per snapshot: the buffer on both sides.

   The measured send ceiling is 215 packets per second at 1472 bytes
   (see the raudp.c header). Four parts per frame at 60 fps would need
   240 and drop packets; three need 180 and leave headroom. So the wire
   carries at most RA_SNAP_PARTS_PER_FRAME parts a frame: a set that
   needs more is sent every second or third frame (ee_core/src/ra.c),
   and a set that fits three parts is sent every frame, as it always
   was. The largest set counted so far needs six parts. */
#define RA_SNAP_PARTS           9
#define RA_SNAP_PARTS_PER_FRAME 3

#define RA_SNAP_MAX_BYTES (RA_SNAP_CHUNK_BYTES * RA_SNAP_PARTS)

/* A watch list entry packs into one word: the address in the low 28
   bits (up to 256 MB of address space) and the read size in the high
   four bits. */
#define RA_WATCH_ADDR(e)          ((e)&0x0FFFFFFF)
#define RA_WATCH_SIZE(e)          ((e) >> 28)
#define RA_WATCH_PACK(addr, size) (((unsigned int)(size) << 28) | ((addr)&0x0FFFFFFF))

/* Watch list file header. count words follow. */
struct ra_watch_file
{
    unsigned int magic;   /* RA_WATCH_MAGIC */
    unsigned int version; /* RA_WATCH_VERSION */
    unsigned int count;   /* entries that follow */
    unsigned int bytes;   /* snapshot size in bytes: sum of the entry sizes */
};

/* ---- Pointer chains ----------------------------------------------------

   Some achievements read through a pointer: the address is not fixed,
   it is held in memory and changes as the game runs. rcheevos calls
   these AddAddress chains. The console resolves them itself, in the
   same frame: reading the pointer on the PC and asking for the target
   next frame would give a value from a frame that no longer exists.

   A set can also index a table: the address is an index times the
   element size plus the table's base, and the index can be one bit or
   one nibble of a byte. One node covers both:

   address = ((parent >> shift) & mask(width)) * scale + offset

   in 32-bit arithmetic, so a negative scale wraps. width 0 keeps the
   whole parent value; a plain pointer step is shift 0, width 0, scale 1.

   The chains travel as an optional tail after the entries. A build that
   does not know the tail's magic stops at count entries and sends
   direct values only, which the client sees in the snapshot size.

   struct ra_watch_file
   unsigned int entries[count]      direct addresses
   struct ra_node_file              only if more bytes follow
   struct ra_node nodes[count]

   Nodes come in dependency order: a node's parent is always earlier in
   the list, so one pass resolves every chain however deep.

   A snapshot then carries the direct values, as before, followed by one
   (address, value) pair per node. The pair states the address the
   console ended up reading, so the client looks its answer up rather
   than walking the chain a second time and hoping both sides agree. An
   unresolved chain -- a null or out-of-range pointer -- reports address
   0, and the client answers that read with zeros, which is what
   rcheevos expects from a pointer that leads nowhere.

   Why the total snapshot size is not in ra_watch_file.bytes: that field
   means "direct values" to every build ever shipped. The console adds
   8 bytes per node to it and reports the total in the snapshot header,
   so the client can tell from the first snapshot whether it is talking
   to a console that follows pointers. */

#define RA_NODE_LEGACY_MAGIC 0x4C4E4152 /* "RANL" */
#define RA_NODE_MAGIC 0x324E4152 /* "RAN2" in little-endian */

/* Node ceiling. Nodes travel with the list into module storage, 20
   bytes each there, and add 8 bytes each to a snapshot. */
#define RA_NODE_MAX 512

/* Node ceiling for a PS1 game. rapops holds the nodes in its module
   image, 12 bytes each. */
#define RA_NODE_MAX_PS1 256

/* Node ceiling of a console that reads only the legacy RANL tail
   (xeRAbora before 2.0, Caduceus, older RiptOPL). */
#define RA_NODE_MAX_LEGACY 128

/* Bytes one node adds to a snapshot: the resolved address and the value. */
#define RA_NODE_PAIR_BYTES 8

struct ra_node_file
{
    unsigned int magic; /* RA_NODE_MAGIC */
    unsigned int count; /* nodes that follow */
};

/* The image hash the list was built for, 32 hex digits without a
   terminator. It closes the file, after the nodes when there are any. */
#define RA_HASH_MAGIC 0x31484152 /* "RAH1" in little-endian */
#define RA_HASH_LEN   32

struct ra_hash_file
{
    unsigned int magic; /* RA_HASH_MAGIC */
    char hash[RA_HASH_LEN];
};

/* One node: some bits of the parent, scaled, plus offset -> read size
   bytes.

   parent is an index, into the entry list when from_node is 0 and into
   the node list when it is 1. offset is the static part of the address
   and can be any 32-bit value. */
struct ra_node
{
    unsigned int w;      /* parent index, from_node flag, read size, shift, width */
    unsigned int offset; /* added after scaling */
    unsigned int scale;  /* multiplies the bits taken from the parent */
};

#define RA_NODE_PARENT(w)    ((w)&0x0FFF)
#define RA_NODE_FROM_NODE(w) (((w) >> 12) & 1)
#define RA_NODE_SIZE(w)      (((w) >> 13) & 7)
#define RA_NODE_SHIFT(w)     (((w) >> 16) & 31)
#define RA_NODE_WIDTH(w)     (((w) >> 21) & 63)
#define RA_NODE_PACK(parent, from_node, size, shift, width)                                         \
    (((unsigned int)(width) << 21) | ((unsigned int)(shift) << 16) | ((unsigned int)(size) << 13) | \
     ((unsigned int)(from_node) << 12) | ((parent)&0x0FFF))

/* ---- Memory patches ------------------------------------------------------

   An optional tail after the hash: struct ra_patch_file, then
   struct ra_patch patches[count]. The console writes them into the
   game's memory every frame. */

/* A write stores the value when memory holds something else. A
   condition compares 8 or 16 bits; when it fails, the next entries
   that carry RA_PATCH_EXT are skipped. */

#define RA_PATCH_MAGIC 0x31584152 /* "RAX1" in little-endian */

/* Entry ceiling: 8 KB in the loader and in module storage. */
#define RA_PATCH_MAX 1024

/* Kinds of patch are numbered 0..15; the client names them. */
#define RA_PATCH_KINDS_MAX 16

struct ra_patch_file
{
    unsigned int magic; /* RA_PATCH_MAGIC */
    unsigned int count; /* low 16 bits: entries that follow; high 16: a bit per kind they came from */
};

#define RA_PATCH_FILE_COUNT(c) ((c) & 0xFFFF)
#define RA_PATCH_FILE_KINDS(c) ((c) >> 16)

struct ra_patch
{
    unsigned int w;     /* operation, flags, address */
    unsigned int value; /* what to write, or the condition */
};

#define RA_PATCH_W8   0 /* write the low 8 bits of value */
#define RA_PATCH_W16  1 /* write the low 16 bits */
#define RA_PATCH_W32  2 /* write all of value */
#define RA_PATCH_COND 3 /* compare; see RA_PATCH_COND_* */

#define RA_PATCH_ONCE 0x08000000 /* write on the first pass only */
#define RA_PATCH_EXT  0x04000000 /* a condition can skip this entry */

#define RA_PATCH_OP(w)                 ((w) >> 28)
#define RA_PATCH_ADDR(w)               ((w) & 0x01FFFFFF)
#define RA_PATCH_PACK(op, flags, addr) (((unsigned int)(op) << 28) | (flags) | ((addr) & 0x01FFFFFF))

/* A condition's value: entries to skip when it fails (0 means 1), the
   comparison, the width and the 16 bits to compare with. */
#define RA_PATCH_COND_SKIP(v) ((v) >> 24)
#define RA_PATCH_COND_KIND(v) (((v) >> 20) & 15)
#define RA_PATCH_COND_8BIT(v) (((v) >> 16) & 1)
#define RA_PATCH_COND_VAL(v)  ((v) & 0xFFFF)

#define RA_PATCH_EQ   0 /* holds when memory == value */
#define RA_PATCH_NE   1
#define RA_PATCH_LT   2
#define RA_PATCH_GT   3
#define RA_PATCH_NAND 4 /* holds when (memory & value) == 0 */
#define RA_PATCH_AND  5

#endif /* __RA_WATCH_H__ */

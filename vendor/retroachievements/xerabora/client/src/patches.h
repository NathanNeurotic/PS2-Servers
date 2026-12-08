/*
  Memory patches for the console: the list compiled in from
  patch_data.c, grouped by kind. The console asks which kinds a game
  has and names the ones it wants with the watch list.
*/
#ifndef XERABORA_PATCHES_H
#define XERABORA_PATCHES_H

#include <stddef.h>

/* The kinds of patch; a kind's number is its bit on the wire. */
#define PATCH_KINDS 8

/* Checks the built-in list. Returns the number of patch groups. */
int patches_load(void);

/* The name of a kind for the console's screen. */
const char *patches_kind_name(int kind);

/* Fills entries with the number of writes each kind makes for an
   executable, found by the console's serial ("SLUS_123.45") and its
   checksum. Returns how many kinds have any. */
int patches_kinds_for(const char *serial, unsigned int crc, int entries[PATCH_KINDS]);

/* Appends the patch tail to a serialized watch list: the entries of
   the kinds whose bits are set in kinds. Returns the new length; len
   unchanged when there is nothing to add or it does not fit. */
int patches_append(unsigned char *buf, int len, size_t cap, const char *serial, unsigned int crc, unsigned int kinds);

#endif

/*
 * JNI bridge between libchdr and the app's VfsRandomAccess.
 *
 * libchdr reads the CHD through four callbacks, which call back into Kotlin
 * (size() and readAt()), so one path serves plain files and Storage Access
 * Framework documents alike. Every failure comes back to Kotlin as an error
 * code; nothing here throws or aborts.
 *
 * A handle is a pointer and may have its top bit set (Android tags heap
 * pointers on arm64), so 0 is the only "no handle" value.
 */
#include <jni.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <libchdr/chd.h>

#define MAX_HUNK_BYTES (16 * 1024 * 1024)
#define READ_CHUNK (256 * 1024)

typedef struct {
    JNIEnv *env;      /* valid only during the JNI call that set it */
    jobject source;   /* global reference to the VfsRandomAccess */
    jmethodID size;
    jmethodID read_at;
    int64_t position;
    chd_file *chd;
    uint32_t hunk_bytes;
    uint32_t hunk_count;
} chd_source;

static int clear_exception(JNIEnv *env)
{
    if ((*env)->ExceptionCheck(env)) {
        (*env)->ExceptionClear(env);
        return 1;
    }
    return 0;
}

static uint64_t source_size(void *user)
{
    chd_source *s = (chd_source *)user;
    jlong size = (*s->env)->CallLongMethod(s->env, s->source, s->size);
    if (clear_exception(s->env) || size < 0)
        return (uint64_t)-1;
    return (uint64_t)size;
}

static size_t source_read(void *out, size_t item, size_t count, void *user)
{
    chd_source *s = (chd_source *)user;
    JNIEnv *env = s->env;
    size_t wanted = item * count;
    size_t done = 0;
    if (item == 0 || wanted / item != count)
        return 0;
    while (done < wanted) {
        jint chunk = (jint)(wanted - done > READ_CHUNK ? READ_CHUNK : wanted - done);
        jbyteArray buffer = (*env)->NewByteArray(env, chunk);
        jint got;
        if (buffer == NULL) {
            clear_exception(env);
            break;
        }
        got = (*env)->CallIntMethod(env, s->source, s->read_at,
                                    (jlong)s->position, buffer, (jint)0, chunk);
        if (clear_exception(env) || got <= 0 || got > chunk) {
            (*env)->DeleteLocalRef(env, buffer);
            break;
        }
        (*env)->GetByteArrayRegion(env, buffer, 0, got, (jbyte *)out + done);
        (*env)->DeleteLocalRef(env, buffer);
        done += (size_t)got;
        s->position += got;
    }
    return done / item;
}

static int source_close(void *user)
{
    (void)user; /* Kotlin owns and closes the file */
    return 0;
}

static int source_seek(void *user, int64_t offset, int whence)
{
    chd_source *s = (chd_source *)user;
    int64_t base;
    if (whence == SEEK_SET) {
        base = 0;
    } else if (whence == SEEK_CUR) {
        base = s->position;
    } else if (whence == SEEK_END) {
        uint64_t size = source_size(user);
        if (size == (uint64_t)-1 || size > (uint64_t)INT64_MAX)
            return -1;
        base = (int64_t)size;
    } else {
        return -1;
    }
    if ((offset < 0 && base < -offset) || (offset > 0 && base > INT64_MAX - offset))
        return -1;
    s->position = base + offset;
    return 0;
}

static const core_file_callbacks SOURCE_CALLBACKS = {
    source_size, source_read, source_close, source_seek
};

static void release(JNIEnv *env, chd_source *s)
{
    if (s == NULL)
        return;
    s->env = env;
    if (s->chd != NULL)
        chd_close(s->chd);
    if (s->source != NULL)
        (*env)->DeleteGlobalRef(env, s->source);
    free(s);
}

static jlong open_failed(JNIEnv *env, jintArray status, jint code)
{
    if (status != NULL && (*env)->GetArrayLength(env, status) > 0)
        (*env)->SetIntArrayRegion(env, status, 0, 1, &code);
    clear_exception(env);
    return 0;
}

/* Returns a handle, or 0 with status[0] set to 1000 + chd_error (-1 for a setup failure). */
JNIEXPORT jlong JNICALL
Java_com_nathanneurotic_ps2servers_compression_ChdNative_nativeOpen(
    JNIEnv *env, jobject thiz, jobject source, jintArray status)
{
    chd_source *s;
    jclass type;
    const chd_header *header;
    chd_error err;
    uint64_t hunks;
    (void)thiz;

    if (source == NULL)
        return open_failed(env, status, -1);
    s = (chd_source *)calloc(1, sizeof(*s));
    if (s == NULL)
        return open_failed(env, status, -1);
    s->env = env;
    type = (*env)->GetObjectClass(env, source);
    s->size = (*env)->GetMethodID(env, type, "size", "()J");
    s->read_at = s->size ? (*env)->GetMethodID(env, type, "readAt", "(J[BII)I") : NULL;
    s->source = (*env)->NewGlobalRef(env, source);
    if (clear_exception(env) || s->size == NULL || s->read_at == NULL || s->source == NULL) {
        release(env, s);
        return open_failed(env, status, -1);
    }
    err = chd_open_core_file_callbacks(&SOURCE_CALLBACKS, s, CHD_OPEN_READ, NULL, &s->chd);
    if (err != CHDERR_NONE) {
        s->chd = NULL;
        release(env, s);
        return open_failed(env, status, 1000 + (jint)err);
    }
    header = chd_get_header(s->chd);
    if (header == NULL || header->hunkbytes == 0 || header->hunkbytes > MAX_HUNK_BYTES) {
        release(env, s);
        return open_failed(env, status, -1);
    }
    hunks = (header->logicalbytes + header->hunkbytes - 1) / header->hunkbytes;
    if (hunks > UINT32_MAX) {
        release(env, s);
        return open_failed(env, status, -1);
    }
    s->hunk_bytes = header->hunkbytes;
    s->hunk_count = (uint32_t)hunks;
    return (jlong)(intptr_t)s;
}

/* Fills out with one hunk. Returns 0, or 1000 + chd_error, or -1 for bad arguments. */
JNIEXPORT jint JNICALL
Java_com_nathanneurotic_ps2servers_compression_ChdNative_nativeReadHunk(
    JNIEnv *env, jobject thiz, jlong handle, jint hunk, jbyteArray out)
{
    chd_source *s = (chd_source *)(intptr_t)handle;
    void *buffer;
    chd_error err;
    (void)thiz;

    if (s == NULL || s->chd == NULL || out == NULL || hunk < 0 ||
        (uint32_t)hunk >= s->hunk_count ||
        (uint32_t)(*env)->GetArrayLength(env, out) < s->hunk_bytes)
        return -1;
    buffer = malloc(s->hunk_bytes);
    if (buffer == NULL)
        return -1;
    s->env = env;
    err = chd_read(s->chd, (uint32_t)hunk, buffer);
    if (err == CHDERR_NONE)
        (*env)->SetByteArrayRegion(env, out, 0, (jsize)s->hunk_bytes, (const jbyte *)buffer);
    free(buffer);
    return err == CHDERR_NONE ? 0 : 1000 + (int)err;
}

JNIEXPORT void JNICALL
Java_com_nathanneurotic_ps2servers_compression_ChdNative_nativeClose(
    JNIEnv *env, jobject thiz, jlong handle)
{
    (void)thiz;
    release(env, (chd_source *)(intptr_t)handle);
}

/*
  The achievement engine's HTTP backend on Android (http.h).

  The engine runs as its own process and Android ships no TLS library a
  native program may link against. Instead of bundling one, each request is
  handed to the app over a loopback socket and the app makes the real HTTPS
  call with the platform's own TLS and certificate store (RaHttpRelay.kt).

  PS2SERVERS_RA_HTTP_RELAY is "<port>:<token>". One connection per request:

    request   token\n url\n user-agent\n content-type\n post-length\n [post bytes]
              (post-length is -1 for a GET)
    reply     status length\n [body bytes]
              (status -1: the request never completed)
*/
#include "http.h"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#define MAX_BODY (64u * 1024u * 1024u)

static int relay_port;
static char relay_token[80];

int http_init(void)
{
    const char *spec = getenv("PS2SERVERS_RA_HTTP_RELAY");
    const char *colon = spec ? strchr(spec, ':') : NULL;

    if (colon == NULL || strlen(colon + 1) >= sizeof(relay_token))
        return -1;
    relay_port = atoi(spec);
    snprintf(relay_token, sizeof(relay_token), "%s", colon + 1);
    return relay_port > 0 && relay_port < 65536 ? 0 : -1;
}

void http_shutdown(void)
{
}

static int send_all(int fd, const char *data, size_t length)
{
    while (length > 0) {
        ssize_t sent = send(fd, data, length, MSG_NOSIGNAL);
        if (sent <= 0)
            return -1;
        data += sent;
        length -= (size_t)sent;
    }
    return 0;
}

static int send_line(int fd, const char *text)
{
    /* A line break inside a field would move every later field. */
    if (text == NULL)
        text = "";
    if (strchr(text, '\n') != NULL || strchr(text, '\r') != NULL)
        return -1;
    return send_all(fd, text, strlen(text)) == 0 ? send_all(fd, "\n", 1) : -1;
}

static int read_all(int fd, char *data, size_t length)
{
    while (length > 0) {
        ssize_t got = recv(fd, data, length, 0);
        if (got <= 0)
            return -1;
        data += got;
        length -= (size_t)got;
    }
    return 0;
}

int http_request(const char *url, const char *post_data, const char *content_type,
                 const char *user_agent, struct http_response *out)
{
    struct sockaddr_in addr;
    struct timeval timeout = {45, 0}; /* the app gives up on the real call at 30 s */
    char line[64];
    size_t used = 0;
    long status = -1;
    unsigned long length = 0;
    int fd, rc = -1;

    memset(out, 0, sizeof(*out));
    out->status = -1;

    fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd >= 0) {
        memset(&addr, 0, sizeof(addr));
        addr.sin_family = AF_INET;
        addr.sin_port = htons((unsigned short)relay_port);
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));

        snprintf(line, sizeof(line), "%ld", post_data ? (long)strlen(post_data) : -1L);
        if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0 &&
            send_line(fd, relay_token) == 0 && send_line(fd, url) == 0 &&
            send_line(fd, user_agent) == 0 && send_line(fd, content_type) == 0 &&
            send_line(fd, line) == 0 &&
            (post_data == NULL || send_all(fd, post_data, strlen(post_data)) == 0)) {
            /* "status length\n", one byte at a time so no body byte is taken. */
            while (used < sizeof(line) - 1 && read_all(fd, line + used, 1) == 0 && line[used] != '\n')
                used++;
            line[used] = '\0';
            if (used > 0 && used < sizeof(line) - 1 &&
                sscanf(line, "%ld %lu", &status, &length) == 2 && status >= 0 && length <= MAX_BODY) {
                out->body = malloc(length + 1);
                if (out->body != NULL && read_all(fd, out->body, length) == 0) {
                    out->body[length] = '\0';
                    out->length = length;
                    out->status = (int)status;
                    rc = 0;
                } else {
                    free(out->body);
                    out->body = NULL;
                }
            }
        }
        close(fd);
    }

    if (out->body == NULL) {
        out->body = calloc(1, 1);
        out->length = 0;
    }
    return rc;
}

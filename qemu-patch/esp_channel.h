/*
 * SPDX-FileCopyrightText: 2026 Prolific Lab
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
/*
 * The channel a BoardEmul device meets its board model on (ADR 0190).
 *
 * The board model listens before QEMU starts; a device connects in its
 * realize() to the address it was given: a Unix socket's path, or
 * "tcp:HOST:PORT" on the loopback where the host has no Unix sockets. What
 * the bytes mean stays with each device; how they are moved is here, once.
 *
 * Installed into the QEMU tree at build time with esp_board_glue.h.
 */

#ifndef ESP_CHANNEL_H
#define ESP_CHANNEL_H

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/cutils.h"

#ifdef _WIN32
/* Winsock comes with QEMU's osdep, which also wraps socket(), connect(),
 * send(), recv() and close() so a socket is an fd here as elsewhere
 * (include/sysemu/os-win32.h). Windows has no SIGPIPE to suppress. */
#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif
#include "qemu/sockets.h"
/* No per-call "don't wait" on Windows: a socket used only that way is made
 * non-blocking instead (esp_channel_never_wait). */
#define ESP_MSG_DONTWAIT 0
#else
#define ESP_MSG_DONTWAIT MSG_DONTWAIT
#include <sys/socket.h>
#include <sys/un.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#endif

#define ESP_CHANNEL_TCP "tcp:"

/*
 * A connected stream to `address`, or -1 with `errp` set, naming `who` (the
 * device) and the address in the message.
 */
static inline int esp_channel_connect(const char *who, const char *address,
                                      Error **errp)
{
    int fd;

    if (!address || !address[0]) {
        error_setg(errp, "%s: no channel address", who);
        return -1;
    }
    if (strncmp(address, ESP_CHANNEL_TCP, strlen(ESP_CHANNEL_TCP)) == 0) {
        const char *hostport = address + strlen(ESP_CHANNEL_TCP);
        const char *colon = strrchr(hostport, ':');
        struct sockaddr_in in = { .sin_family = AF_INET };
        char host[64];
        unsigned long port;
        int one = 1;

        if (!colon || (size_t)(colon - hostport) >= sizeof(host)) {
            error_setg(errp, "%s: '%s' is not tcp:HOST:PORT", who, address);
            return -1;
        }
        memcpy(host, hostport, colon - hostport);
        host[colon - hostport] = 0;
        if (qemu_strtoul(colon + 1, NULL, 10, &port) < 0 || !port || port > 65535
            || inet_pton(AF_INET, host, &in.sin_addr) != 1) {
            error_setg(errp, "%s: '%s' is not tcp:HOST:PORT", who, address);
            return -1;
        }
        in.sin_port = htons((uint16_t)port);
        fd = socket(AF_INET, SOCK_STREAM, 0);
        if (fd < 0 || connect(fd, (struct sockaddr *)&in, sizeof(in)) < 0) {
            error_setg_errno(errp, errno, "%s: connect(%s)", who, address);
            if (fd >= 0) {
                close(fd);
            }
            return -1;
        }
        /* Small messages, each waited on: no batching on the loopback. */
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
        return fd;
    } else {
#ifdef _WIN32
        /* The board side listens on TCP on Windows (ADR 0190, 0191). */
        error_setg(errp, "%s: '%s' is a path; on Windows a channel is "
                   "tcp:HOST:PORT", who, address);
        return -1;
#else
        struct sockaddr_un un = { .sun_family = AF_UNIX };

        if (strlen(address) >= sizeof(un.sun_path)) {
            error_setg(errp, "%s: socket path too long: %s", who, address);
            return -1;
        }
        pstrcpy(un.sun_path, sizeof(un.sun_path), address);
        fd = socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0 || connect(fd, (struct sockaddr *)&un, sizeof(un)) < 0) {
            error_setg_errno(errp, errno, "%s: connect(%s)", who, address);
            if (fd >= 0) {
                close(fd);
            }
            return -1;
        }
        return fd;
#endif
    }
}

/*
 * For a socket every call on which passes ESP_MSG_DONTWAIT: on POSIX the flag
 * does it per call; on Windows, which has no such flag, the socket itself is
 * made non-blocking.
 */
static inline void esp_channel_never_wait(int fd)
{
#ifdef _WIN32
    qemu_socket_set_nonblock(fd);
#else
    (void)fd;
#endif
}

/* All `len` bytes to `fd`; false if the other end is gone. Never SIGPIPE. */
static inline bool esp_channel_send_all(int fd, const void *buf, size_t len)
{
    const uint8_t *p = buf;

    while (len) {
        ssize_t n = send(fd, p, len, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) {
                continue;
            }
            return false;
        }
        p += n;
        len -= n;
    }
    return true;
}

/* Exactly `len` bytes from `fd`; false if it closed or failed first. */
static inline bool esp_channel_recv_all(int fd, void *buf, size_t len)
{
    uint8_t *p = buf;

    while (len) {
        ssize_t n = recv(fd, p, len, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) {
                continue;
            }
            return false;
        }
        p += n;
        len -= n;
    }
    return true;
}

#endif

#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static int request_release(int socket_fd, const struct sockaddr_un *address) {
    const struct timeval timeout = {.tv_sec = 2};
    if (setsockopt(socket_fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) ||
        setsockopt(socket_fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) ||
        connect(socket_fd, (const struct sockaddr *)address, sizeof(*address)))
        return -1;

    static const char ready[] = "display.ready\n";
    static const char released[] = "display.released\n";
    char reply[sizeof(released) - 1];
    ssize_t sent = send(socket_fd, ready, sizeof(ready) - 1, MSG_NOSIGNAL);
    if (sent < 0)
        return -1;
    if (sent != sizeof(ready) - 1) {
        errno = EPROTO;
        return -1;
    }
    ssize_t received = recv(socket_fd, reply, sizeof(reply), MSG_WAITALL);
    if (received < 0)
        return -1;
    if (received != sizeof(reply) || memcmp(reply, released, sizeof(reply))) {
        errno = EPROTO;
        return -1;
    }
    return 0;
}

int display_handoff(const char *path, int framebuffer) {
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    if (strlen(path) >= sizeof(address.sun_path)) {
        errno = ENAMETOOLONG;
        return -1;
    }
    strcpy(address.sun_path, path);

    /* The splash runs in the boot runlevel but may still be opening its socket. */
    for (int attempt = 0; attempt < 11; attempt++) {
        int socket_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
        if (socket_fd < 0)
            return -1;
        int result = request_release(socket_fd, &address);
        int error = errno;
        close(socket_fd);
        if (result == 0)
            break;
        if (error != ENOENT && error != ECONNREFUSED) {
            errno = error;
            return -1;
        }
        if (attempt < 10) {
            const struct timespec delay = {.tv_nsec = 100000000};
            nanosleep(&delay, NULL);
        }
    }
    /* Also protects fallback when a late splash owns the framebuffer but has no socket yet. */
    return flock(framebuffer, LOCK_EX | LOCK_NB);
}

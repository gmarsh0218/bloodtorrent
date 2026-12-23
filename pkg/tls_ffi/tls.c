// Linux, OpenSSL 3. One connection belongs to one blocking worker.
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <openssl/err.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    SSL *ssl;
    int fd;
    int64_t end;
    sigset_t previous;
} Conn;

enum { IO = -1, TIMEOUT = -2, VERIFY = -3, INVALID = -4 };

static int64_t now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return INT64_MAX;
    return t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int ready(Conn *c, short events) {
    for (;;) {
        int64_t left = c->end - now_ms();
        if (left <= 0) return TIMEOUT;
        struct pollfd p = { .fd = c->fd, .events = events };
        int n = poll(&p, 1, (int)left);
        if (n > 0) return (p.revents & POLLNVAL) ? IO : 1;
        if (!n) return TIMEOUT;
        if (errno != EINTR) return IO;
    }
}

// Never change the process signal disposition. Drain a newly blocked SIGPIPE
// before restoring the worker mask, leaving already blocked signals alone.
void bt_tls_close(Conn *c) {
    SSL_free(c->ssl);
    if (c->fd >= 0) close(c->fd);
    ERR_clear_error();
    if (!sigismember(&c->previous, SIGPIPE)) {
        sigset_t pipe;
        sigemptyset(&pipe);
        sigaddset(&pipe, SIGPIPE);
        const struct timespec zero = {0};
        while (sigtimedwait(&pipe, NULL, &zero) < 0 && errno == EINTR) {}
    }
    pthread_sigmask(SIG_SETMASK, &c->previous, NULL);
    free(c);
}

static int dial(Conn *c, const char *ip, uint16_t port) {
    struct sockaddr_in v4 = { .sin_family = AF_INET, .sin_port = htons(port) };
    struct sockaddr_in6 v6 = { .sin6_family = AF_INET6, .sin6_port = htons(port) };
    struct sockaddr *addr;
    socklen_t len;
    if (inet_pton(AF_INET, ip, &v4.sin_addr) == 1) {
        addr = (struct sockaddr *)&v4;
        len = sizeof v4;
    } else if (inet_pton(AF_INET6, ip, &v6.sin6_addr) == 1) {
        addr = (struct sockaddr *)&v6;
        len = sizeof v6;
    } else return INVALID;
    c->fd = socket(addr->sa_family, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (c->fd < 0) return IO;
    if (!connect(c->fd, addr, len)) return 1;
    if (errno != EINPROGRESS) return IO;
    int result = ready(c, POLLOUT);
    if (result < 0) return result;
    int err;
    len = sizeof err;
    return getsockopt(c->fd, SOL_SOCKET, SO_ERROR, &err, &len) || err ? IO : 1;
}

enum Operation { HANDSHAKE, SEND, RECEIVE };

static int transfer(Conn *c, enum Operation op, const void *src, void *dst, int len) {
    for (;;) {
        if (now_ms() >= c->end) return TIMEOUT;
        ERR_clear_error();
        int n = op == HANDSHAKE ? SSL_connect(c->ssl)
              : op == SEND ? SSL_write(c->ssl, src, len)
              : SSL_read(c->ssl, dst, len);
        if (n > 0) return now_ms() >= c->end ? TIMEOUT : n;
        int err = SSL_get_error(c->ssl, n);
        if (err == SSL_ERROR_ZERO_RETURN && op == RECEIVE)
            return now_ms() >= c->end ? TIMEOUT : 0;
        if (err != SSL_ERROR_WANT_READ && err != SSL_ERROR_WANT_WRITE)
            return SSL_get_verify_result(c->ssl) == X509_V_OK ? IO : VERIFY;
        int rc = ready(c, err == SSL_ERROR_WANT_READ ? POLLIN : POLLOUT);
        if (rc < 0) return rc;
    }
}

static SSL *client(const char *host, const char *ca) {
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx) return NULL;
    // Return to the deadline check even for a stream of non-application records.
    SSL_CTX_clear_mode(ctx, SSL_MODE_AUTO_RETRY);
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
    SSL_CTX_set_options(ctx, SSL_OP_NO_COMPRESSION | SSL_OP_NO_RENEGOTIATION);
    SSL_CTX_clear_options(ctx, SSL_OP_IGNORE_UNEXPECTED_EOF);
    SSL *ssl = NULL;
    if (SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION) &&
        (*ca ? SSL_CTX_load_verify_file(ctx, ca) : SSL_CTX_set_default_verify_paths(ctx)))
        ssl = SSL_new(ctx);
    SSL_CTX_free(ctx);
    if (!ssl) return NULL;
    struct in6_addr buf;
    SSL_set_hostflags(ssl, X509_CHECK_FLAG_NO_PARTIAL_WILDCARDS);
    if (inet_pton(AF_INET, host, &buf) == 1 || inet_pton(AF_INET6, host, &buf) == 1) {
        if (X509_VERIFY_PARAM_set1_ip_asc(SSL_get0_param(ssl), host)) return ssl;
    } else if (SSL_set1_host(ssl, host) && SSL_set_tlsext_host_name(ssl, host)) return ssl;
    SSL_free(ssl);
    return NULL;
}

Conn *bt_tls_open(const char *ip, uint16_t port, const char *host, const char *ca,
                  uint64_t ms, const uint8_t *request, size_t len, int32_t *error) {
    *error = IO;
    int64_t start = now_ms();
    if (start == INT64_MAX || ms > INT_MAX || len > INT_MAX) return NULL;
    Conn *c = calloc(1, sizeof *c);
    if (!c) return NULL;
    c->fd = -1;
    c->end = start + (int64_t)ms;
    sigset_t pipe;
    sigemptyset(&pipe);
    sigaddset(&pipe, SIGPIPE);
    if (pthread_sigmask(SIG_BLOCK, &pipe, &c->previous)) {
        free(c);
        return NULL;
    }
    int rc = ms ? dial(c, ip, port) : TIMEOUT;
    if (rc < 0) goto fail;
    c->ssl = client(host, ca);
    rc = IO;
    if (!c->ssl || !SSL_set_fd(c->ssl, c->fd)) goto fail;
    rc = transfer(c, HANDSHAKE, NULL, NULL, 0);
    if (rc < 0) goto fail;
    while (len) {
        rc = transfer(c, SEND, request, NULL, (int)len);
        if (rc < 0) goto fail;
        request += rc;
        len -= rc;
    }
    return c;
fail:
    *error = rc;
    bt_tls_close(c);
    return NULL;
}

int32_t bt_tls_read(Conn *c, uint8_t *out, size_t cap) {
    if (!cap || cap > INT_MAX) return IO;
    return transfer(c, RECEIVE, NULL, out, (int)cap);
}

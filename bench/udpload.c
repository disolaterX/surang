#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define MAX_WINDOW 4096
#define LOST_AFTER 0.5

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

static void fail(const char *what) {
    perror(what);
    exit(1);
}

static int open_socket(void) {
    int s = socket(AF_INET, SOCK_DGRAM, 0), size = 8 << 20;
    if (s < 0) fail("socket");
    if (setsockopt(s, SOL_SOCKET, SO_RCVBUFFORCE, &size, sizeof size) || setsockopt(s, SOL_SOCKET, SO_SNDBUFFORCE, &size, sizeof size)) fail("setsockopt");
    return s;
}

static void echo(struct sockaddr_in at) {
    static char data[65536];
    int s = open_socket();
    if (bind(s, (struct sockaddr *)&at, sizeof at)) fail("bind");
    for (;;) {
        struct sockaddr_in peer;
        socklen_t length = sizeof peer;
        ssize_t n = recvfrom(s, data, sizeof data, 0, (struct sockaddr *)&peer, &length);
        if (n >= 0) sendto(s, data, n, 0, (struct sockaddr *)&peer, length);
    }
}

static void load(struct sockaddr_in to, int size, int window, double rate, double seconds) {
    static char out[65536], in[65536];
    static double sent_at[MAX_WINDOW];
    static uint64_t sent_as[MAX_WINDOW];
    uint64_t sent = 0, received = 0, lost = 0;
    int s = open_socket();
    if (connect(s, (struct sockaddr *)&to, sizeof to)) fail("connect");
    double began = now(), end = began + seconds, last_sweep = began;
    for (int i = 0; i < window; i++) sent_as[i] = UINT64_MAX;
    for (;;) {
        double t = now();
        if (t >= end + (rate > 0 ? 0.5 : 0)) break;
        int moved = 0;
        if (t < end && rate > 0) {
            while (sent < (uint64_t)((t - began) * rate)) {
                memcpy(out, &sent, sizeof sent);
                send(s, out, size, MSG_DONTWAIT);
                sent++;
                moved = 1;
            }
        }
        if (rate <= 0 && (sent == 0 || t - last_sweep > 0.01)) {
            last_sweep = t;
            for (int i = 0; i < window; i++) {
                if (sent_as[i] != UINT64_MAX && t - sent_at[i] < LOST_AFTER) continue;
                if (sent_as[i] != UINT64_MAX) lost++;
                sent_as[i] = sent;
                sent_at[i] = t;
                memcpy(out, &sent, sizeof sent);
                memcpy(out + 8, &i, sizeof i);
                send(s, out, size, 0);
                sent++;
            }
        }
        for (int k = 0; k < 64; k++) {
            ssize_t n = recv(s, in, sizeof in, MSG_DONTWAIT);
            if (n < 0) break;
            moved = 1;
            if (n != size) continue;
            if (rate > 0) {
                received++;
                continue;
            }
            uint64_t number;
            int slot;
            memcpy(&number, in, sizeof number);
            memcpy(&slot, in + 8, sizeof slot);
            if (slot < 0 || slot >= window || sent_as[slot] != number) continue;
            received++;
            sent_as[slot] = sent;
            sent_at[slot] = t;
            memcpy(out, &sent, sizeof sent);
            memcpy(out + 8, &slot, sizeof slot);
            send(s, out, size, 0);
            sent++;
        }
        if (!moved) {
            struct pollfd wait = {.fd = s, .events = POLLIN};
            struct timespec pause = {0, 200000};
            ppoll(&wait, 1, &pause, NULL);
        }
    }
    if (rate > 0) lost = sent - received;
    printf("{\"sent\": %llu, \"received\": %llu, \"lost\": %llu}\n", (unsigned long long)sent, (unsigned long long)received, (unsigned long long)lost);
}

int main(int count, char **args) {
    if (count < 4) {
        fprintf(stderr, "udpload echo ADDRESS PORT\nudpload load ADDRESS PORT SIZE WINDOW PACKETS_PER_SECOND SECONDS (0 packets per second: as fast as the window allows)\n");
        return 2;
    }
    struct sockaddr_in at = {.sin_family = AF_INET, .sin_port = htons(atoi(args[3]))};
    if (inet_pton(AF_INET, args[2], &at.sin_addr) != 1) return 2;
    if (!strcmp(args[1], "echo")) echo(at);
    if (count != 8) return 2;
    int size = atoi(args[4]), window = atoi(args[5]);
    if (size < 12 || size > 65507 || window < 1 || window > MAX_WINDOW) return 2;
    load(at, size, window, atof(args[6]), atof(args[7]));
}

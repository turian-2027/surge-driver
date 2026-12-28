/* Preloaded with fixed_seeds.c into the process that is copied for each request.
 *
 * A copy must play what a fresh process plays. Three things need help:
 * - Threads. fork() copies one, and a plug-in needs two: the one that plays, and its own message
 *   thread, which finishes every change of effect. So the message thread makes the copy, at a
 *   moment when it has nothing to do and goes to sleep. The copy then starts a new thread that
 *   plays, and that one passes for the thread that made the plug-in.
 * - Sockets. All copies would share them, so each copy takes its own.
 * - Memory that an effect reads and never sets. It must be empty. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <malloc.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "preloaded.h"

static pthread_t maker;                /* the thread that made the plug-in */
static __thread int passes_for_maker;
#define MOST_QUEUES 8
#define HIGHEST 1024                   /* file descriptor, the usual limit of a process */
static int queues[MOST_QUEUES][2];     /* pairs of sockets that say "there is a message" */
static int queue_count;
static unsigned long sleeps;           /* of the message thread, each time without a message */
static int held;                       /* whether the message thread waits to make a copy */
static int (*make_copy)(void);         /* returns 0 in the copy, and its process ID outside */
static int copy_id;
static sem_t wanted, made;

static pthread_t this_thread(void) {
    pthread_t self;
    __asm__("mov %%fs:0, %0" : "=r"(self)); /* what glibc's own pthread_self() does */
    return self;
}

static void wait_for(sem_t *semaphore) {
    while (sem_wait(semaphore) && errno == EINTR) {
    }
}

/* The plug-in's host asks this to find out whether it may go on, or must wait for its maker. */
pthread_t pthread_self(void) {
    if (passes_for_maker && called_from(__builtin_return_address(0), HOST)) return maker;
    return this_thread();
}

int socketpair(int domain, int type, int protocol, int ends[2]) {
    int result = (int)syscall(SYS_socketpair, domain, type, protocol, ends);
    if (result == 0 && !held) {
        int number = __atomic_fetch_add(&queue_count, 1, __ATOMIC_SEQ_CST);
        if (number < MOST_QUEUES) memcpy(queues[number], ends, sizeof queues[number]);
    }
    return result;
}

int nanosleep(const struct timespec *time, struct timespec *left) {
    if (called_from(__builtin_return_address(0), PLUGIN)) {
        __atomic_fetch_add(&sleeps, 1, __ATOMIC_SEQ_CST);
        while (__atomic_load_n(&held, __ATOMIC_SEQ_CST) && this_thread() != maker) {
            wait_for(&wanted);
            copy_id = make_copy();
            if (copy_id == 0)
                held = 0; /* This is the copy. Its message thread goes on. */
            else
                sem_post(&made);
        }
    }
    return (int)syscall(SYS_nanosleep, time, left);
}

/* Star Child of Airwindows, for one, starts at a position that it never sets. In a fresh process
 * that is zero, because nobody used its memory before. Here it would be what earlier work left
 * there. So hand out zeros only. */
extern void *__libc_realloc(void *, size_t);
extern void *__libc_memalign(size_t, size_t);

void *malloc(size_t size) { return calloc(1, size); }

void *realloc(void *old, size_t size) {
    size_t before = malloc_usable_size(old);
    char *moved = __libc_realloc(old, size);
    size_t now = moved ? malloc_usable_size(moved) : 0;
    if (now > before) memset(moved + before, 0, now - before);
    return moved;
}

void *memalign(size_t alignment, size_t size) {
    void *memory = __libc_memalign(alignment, size);
    return memory ? memset(memory, 0, size) : NULL;
}

void *aligned_alloc(size_t alignment, size_t size) { return memalign(alignment, size); }

int posix_memalign(void **memory, size_t alignment, size_t size) {
    *memory = memalign(alignment, size);
    return *memory ? 0 : ENOMEM;
}

/* Keep the message thread asleep from now on, except to make copies. */
void surge_driver_hold(int (*make)(void)) {
    maker = this_thread();
    make_copy = make;
    sem_init(&wanted, 0, 0);
    sem_init(&made, 0, 0);
    __atomic_store_n(&held, 1, __ATOMIC_SEQ_CST);
}

/* Returns the process ID of the new copy, or -1. */
int surge_driver_copy(void) {
    sem_post(&wanted);
    wait_for(&made);
    return copy_id;
}

/* Let this file descriptor mean another socket from now on. */
static int replace(int old, int new) {
    int flags = fcntl(old, F_GETFL);
    return flags == -1 || dup2(new, old) == -1 || fcntl(old, F_SETFL, flags) || close(new);
}

/* Replace a queue by a new one, with the same unread bytes at both ends. */
static int own_queue(const int ends[2]) {
    int fresh[2];
    char unread[4096];
    if (syscall(SYS_socketpair, AF_LOCAL, SOCK_STREAM, 0, fresh)) return -1;
    for (int i = 0; i < 2; i++) {
        ssize_t size = recv(ends[i], unread, sizeof unread, MSG_PEEK | MSG_DONTWAIT);
        if (size > 0 && write(fresh[1 - i], unread, (size_t)size) != size) return -1;
    }
    return replace(ends[0], fresh[0]) || replace(ends[1], fresh[1]) ? -1 : 0;
}

static int is_queue(int descriptor) {
    for (int i = 0; i < queue_count; i++)
        if (descriptor == queues[i][0] || descriptor == queues[i][1]) return 1;
    return 0;
}

/* In a copy: share no socket with the process that made it, nor with its other copies.
 *
 * Both the plug-in and its host write a byte for each message. Nobody reads those of the host. In a
 * shared socket they add up, until it is full and the next copy waits forever. The one other socket
 * leads to the X server. Nothing that plays needs it, so it gets one that leads nowhere. */
int surge_driver_own_sockets(void) {
    struct stat found;
    int others[MOST_QUEUES], count = 0, nowhere[2];
    if (queue_count > MOST_QUEUES) return -1;
    for (int i = 0; i < queue_count; i++)
        if (own_queue(queues[i])) return -1;
    for (int i = 3; i < HIGHEST; i++) {
        if (is_queue(i) || fstat(i, &found) || !S_ISSOCK(found.st_mode)) continue;
        if (count == MOST_QUEUES) return -1;
        others[count++] = i;
    }
    for (int i = 0; i < count; i++) { /* nowhere[1] stays open, and silent */
        if (syscall(SYS_socketpair, AF_LOCAL, SOCK_STREAM, 0, nowhere)) return -1;
        if (replace(others[i], nowhere[0])) return -1;
    }
    return 0;
}

/* In a copy: let this thread play. */
void surge_driver_pass_for_maker(void) { passes_for_maker = 1; }

/* Wait until the message thread has no message left. Returns -1 after ten seconds. */
int surge_driver_wait_for_messages(void) {
    /* It may be on its way to sleep without our last message, so wait for the sleep after that. */
    const unsigned long enough = __atomic_load_n(&sleeps, __ATOMIC_SEQ_CST) + 2;
    const struct timespec moment = {0, 100000};
    for (int tries = 0; tries < 100000; tries++) {
        if (__atomic_load_n(&sleeps, __ATOMIC_SEQ_CST) >= enough) return 0;
        syscall(SYS_nanosleep, &moment, NULL);
    }
    return -1;
}

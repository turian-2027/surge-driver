/* Loaded with LD_PRELOAD. Logs every rand() and srand() call, and can make rand() constant. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <execinfo.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

static void note(const char *what, long value, void *caller) {
    static __thread int busy;
    const char *path = getenv("RAND_LOG");
    if (!path || busy) return;
    busy = 1;
    Dl_info info = {0};
    dladdr(caller, &info);
    const char *file = info.dli_fname ? strrchr(info.dli_fname, '/') : 0;
    FILE *log = fopen(path, "a");
    if (log) {
        fprintf(log, "%s\t%ld\t%s\t%lx\t%s\n", what, value, syscall(SYS_gettid) == getpid() ? "main" : "other",
                (unsigned long)((char *)caller - (char *)info.dli_fbase), file ? file + 1 : "?");
        fclose(log);
    }
    busy = 0;
}

int rand(void) {
    static int (*real)(void);
    if (!real) real = (int (*)(void))dlsym(RTLD_NEXT, "rand");
    int value = getenv("RAND_CONSTANT") ? 1234567891 : real();
    note("rand", value, __builtin_return_address(0));
    return value;
}

void srand(unsigned seed) {
    static void (*real)(unsigned);
    if (!real) real = (void (*)(unsigned))dlsym(RTLD_NEXT, "srand");
    note("srand", seed, __builtin_return_address(0));
    real(seed);
}

void srandom(unsigned seed) {
    static void (*real)(unsigned);
    if (!real) real = (void (*)(unsigned))dlsym(RTLD_NEXT, "srandom");
    note("srandom", seed, __builtin_return_address(0));
    real(seed);
}

/* Preloaded into a render process, so that one seed decides every random number Surge draws.
 *
 * Surge XT Effects 1.4.0 takes its seeds from three places that no caller can set:
 * - rand(), in Airwindows. The VST3 SDK reseeds it from a memory address, so srand() is ignored.
 * - std::random_device, in Tape and Spring Reverb.
 * - the C++ system clock, in the generator that its other effects share. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t seed;

/* SplitMix64: neighbouring seeds give unrelated numbers. */
static uint64_t mixed(uint64_t stream) {
    uint64_t z = seed + stream * 0x9e3779b97f4a7c15u;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9u;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebu;
    return z ^ (z >> 31);
}

__attribute__((constructor)) static void start(void) {
    const char *text = getenv("SURGE_DRIVER_SEED");
    void (*real)(unsigned) = (void (*)(unsigned))dlsym(RTLD_NEXT, "srand");
    if (!text || !real) abort();
    seed = strtoull(text, NULL, 10);
    real((unsigned)mixed(1));
    setenv("SURGE_DRIVER_SEED_LOADED", "1", 1); /* seeding.py checks that we ran */
}

void srand(unsigned ignored) { (void)ignored; }

/* std::random_device::_M_getval() */
unsigned _ZNSt13random_device9_M_getvalEv(void *self) {
    static uint64_t calls;
    (void)self;
    return (unsigned)mixed(3 + __atomic_fetch_add(&calls, 1, __ATOMIC_RELAXED));
}

/* std::chrono::system_clock::now(). Only a plug-in gets the fixed time. */
int64_t _ZNSt6chrono3_V212system_clock3nowEv(void) {
    Dl_info caller;
    if (dladdr(__builtin_return_address(0), &caller) && caller.dli_fname &&
        strstr(caller.dli_fname, ".vst3/"))
        return (int64_t)(mixed(2) >> 2);
    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    return now.tv_sec * INT64_C(1000000000) + now.tv_nsec;
}

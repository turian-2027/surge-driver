/* Preloaded into a render process, so that one seed decides every random number Surge draws.
 *
 * Surge XT Effects 1.4.0 takes its seeds from three places that no caller can set:
 * - rand(), in Airwindows. The VST3 SDK reseeds it from a memory address, so srand() is ignored.
 * - std::random_device, in Tape and Spring Reverb.
 * - the C++ system clock, in the generators that its other effects share. The plug-in seeds those
 *   when it is made, so a copy of a process that holds one gets their new state by hand. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "preloaded.h"

#define MOST_GENERATORS 16

static uint64_t seed, rand_calls, device_calls;
static uint64_t *generators[MOST_GENERATORS];
static int generator_count;
static void (*real_srand)(unsigned);

/* SplitMix64: neighbouring seeds give unrelated numbers. */
static uint64_t mixed(uint64_t stream) {
    uint64_t z = seed + stream * 0x9e3779b97f4a7c15u;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9u;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebu;
    return z ^ (z >> 31);
}

static int64_t fixed_time(void) { return (int64_t)(mixed(2) >> 2); }

/* What a std::minstd_rand holds once it is seeded with the fixed time. */
static uint64_t generator_state(void) {
    uint64_t state = (uint64_t)fixed_time() % 2147483647u;
    return state ? state : 1;
}

__attribute__((constructor)) static void start(void) {
    const char *text = getenv("SURGE_DRIVER_SEED");
    real_srand = (void (*)(unsigned))dlsym(RTLD_NEXT, "srand");
    if (!text || !real_srand) abort();
    seed = strtoull(text, NULL, 10);
    real_srand((unsigned)mixed(1));
    setenv("SURGE_DRIVER_SEED_LOADED", "1", 1); /* seeding.py checks that we ran */
}

int called_from(void *address, const char *part_of_path) {
    Dl_info caller;
    return dladdr(address, &caller) && caller.dli_fname && strstr(caller.dli_fname, part_of_path);
}

void srand(unsigned ignored) { (void)ignored; }

int rand(void) {
    __atomic_fetch_add(&rand_calls, 1, __ATOMIC_RELAXED);
    return (int)random(); /* glibc's rand() is the same function */
}

/* std::random_device::_M_getval() */
unsigned _ZNSt13random_device9_M_getvalEv(void *self) {
    (void)self;
    return (unsigned)mixed(3 + __atomic_fetch_add(&device_calls, 1, __ATOMIC_RELAXED));
}

/* std::chrono::system_clock::now(). Only a plug-in gets the fixed time. */
int64_t _ZNSt6chrono3_V212system_clock3nowEv(void) {
    if (called_from(__builtin_return_address(0), PLUGIN)) return fixed_time();
    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    return now.tv_sec * INT64_C(1000000000) + now.tv_nsec;
}

/* Find the generators of a plug-in that has drawn nothing yet: they still hold their first state.
 * Returns how many there are, or -1. */
int surge_driver_find_generators(void) {
    const uint64_t state = generator_state();
    FILE *maps = fopen("/proc/self/maps", "r");
    char line[8192], mode[5];
    uintptr_t from, to;
    if (!maps) return -1;
    generator_count = 0;
    while (fgets(line, sizeof line, maps)) {
        if (sscanf(line, "%lx-%lx %4s", &from, &to, mode) != 3 || strcmp(mode, "rw-p")) continue;
        if (from <= (uintptr_t)&state && (uintptr_t)&state < to) continue;
        for (uint64_t *word = (uint64_t *)from; word < (uint64_t *)to; word++) {
            if (*word != state) continue;
            if (generator_count == MOST_GENERATORS) return -1;
            generators[generator_count++] = word;
        }
    }
    fclose(maps);
    return generator_count;
}

/* Put this process where it would be if it had started with this seed. */
void surge_driver_use_seed(uint64_t value) {
    seed = value;
    real_srand((unsigned)mixed(1));
    for (uint64_t call = 0; call < rand_calls; call++) random();
    for (int i = 0; i < generator_count; i++) *generators[i] = generator_state();
}

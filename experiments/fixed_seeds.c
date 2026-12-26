/* Loaded with LD_PRELOAD. Gives Surge XT Effects the same random numbers in every process.
 * - srand() does nothing, so rand() always starts from its default seed.
 * - std::random_device counts up from a fixed number.
 * - The C++ system clock stands still for Surge, which uses it as a seed. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <string.h>

void srand(unsigned seed) { (void)seed; }

unsigned _ZNSt13random_device9_M_getvalEv(void *self) {
    static unsigned count = 20261226;
    (void)self;
    return __atomic_fetch_add(&count, 1, __ATOMIC_RELAXED);
}

int64_t _ZNSt6chrono3_V212system_clock3nowEv(void) {
    static int64_t (*real)(void);
    Dl_info info = {0};
    if (dladdr(__builtin_return_address(0), &info) && info.dli_fname && strstr(info.dli_fname, "Surge XT"))
        return 1700000000000000000;
    if (!real) real = (int64_t (*)(void))dlsym(RTLD_NEXT, "_ZNSt6chrono3_V212system_clock3nowEv");
    return real();
}

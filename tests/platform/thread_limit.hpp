// tests/platform/thread_limit.hpp - a process at its thread limit, for the tests. Included by one file of a test.
#pragma once

#include <atomic>

/// The threads that can still be started; -1: no limit. Only glibc's std::thread is refused one.
inline std::atomic<int> spare_threads{-1};

#if defined(__GLIBC__)
#include <cerrno>
#include <dlfcn.h>
#include <pthread.h>

// the C library's pthread_create as std::thread calls it
extern "C" int pthread_create(pthread_t* t, const pthread_attr_t* attr, void* (*start)(void*), void* arg) noexcept {
    static const auto real = reinterpret_cast<decltype(&pthread_create)>(dlsym(RTLD_NEXT, "pthread_create"));
    if (spare_threads == 0) return EAGAIN;
    if (spare_threads > 0) --spare_threads;
    return real(t, attr, start, arg);
}
#endif

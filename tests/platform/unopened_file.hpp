// tests/platform/unopened_file.hpp - a file that is there and cannot be opened, for the tests (Linux; elsewhere the
// limits hold nothing back and kFilesStayClosed is false).
#pragma once

#include "drop_capability.hpp"

#include <string>
#include <utility>

#if defined(__linux__)
#include <sys/resource.h>
#include <sys/stat.h>

inline constexpr bool kFilesStayClosed = true;

/// While it lives, this process can open `n` files more.
class SpareDescriptors {
public:
    explicit SpareDescriptors(int n) {
        const int next = ::dup(STDOUT_FILENO);
        ::close(next);
        ::getrlimit(RLIMIT_NOFILE, &was_);
        rlimit few = was_;
        few.rlim_cur = (rlim_t) (next + n);
        ::setrlimit(RLIMIT_NOFILE, &few);
    }
    ~SpareDescriptors() { ::setrlimit(RLIMIT_NOFILE, &was_); }
    SpareDescriptors(const SpareDescriptors&) = delete;
    SpareDescriptors& operator=(const SpareDescriptors&) = delete;

private:
    rlimit was_{};
};

/// While it lives, this thread and those it starts cannot open `path`, as root neither; then it opens again.
class ClosedFile {
public:
    explicit ClosedFile(std::string path)
        : path_(std::move(path)), override_(set_effective_capability(CAP_DAC_OVERRIDE, false)),
          search_(set_effective_capability(CAP_DAC_READ_SEARCH, false)) {
        ::chmod(path_.c_str(), 0);
    }
    ~ClosedFile() {
        ::chmod(path_.c_str(), 0600);
        if (override_) set_effective_capability(CAP_DAC_OVERRIDE, true);
        if (search_) set_effective_capability(CAP_DAC_READ_SEARCH, true);
    }
    ClosedFile(const ClosedFile&) = delete;
    ClosedFile& operator=(const ClosedFile&) = delete;

private:
    std::string path_;
    bool override_, search_;
};
#else
inline constexpr bool kFilesStayClosed = false;
struct SpareDescriptors {
    explicit SpareDescriptors(int) {}
};
struct ClosedFile {
    explicit ClosedFile(const std::string&) {}
};
#endif

// tests/platform/drop_capability.hpp - a test run as root gives up the capability that lifts the limit it checks.
#pragma once

#if defined(__linux__)
#include <linux/capability.h>
#include <sys/syscall.h>
#include <unistd.h>

/// Takes `cap` out of this thread's effective capabilities, or puts it back where it is permitted. True when the call
/// changed them.
inline bool set_effective_capability(unsigned cap, bool on) {
    __user_cap_header_struct head{_LINUX_CAPABILITY_VERSION_3, 0};
    __user_cap_data_struct data[_LINUX_CAPABILITY_U32S_3]{};
    if (syscall(SYS_capget, &head, data) != 0) return false;
    auto& set = data[cap / 32].effective;
    const unsigned was = set, bit = 1u << (cap % 32);
    set = on ? was | bit : was & ~bit;
    return set != was && syscall(SYS_capset, &head, data) == 0;
}
#endif

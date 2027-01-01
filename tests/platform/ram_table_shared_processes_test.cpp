// tests/platform/ram_table_shared_processes_test.cpp - cross-process shared RAM table: fork-based
// fixtures for the pool attacher/owner lifecycle (barrier race, owner death, survivor, zombie owner).
// Lives under tests/platform because it drives real processes (fork/pipe/waitpid), like memory_test.
#include "../core/loader_test_fixture.hpp"

#include "basalt/core/loader.hpp"
#include "basalt/core/ram_table.hpp"
#include "basalt/log.hpp"
#include "basalt/platform/clock.hpp"
#include "basalt/platform/file.hpp"
#include "basalt/platform/memory.hpp"
#include "basalt/platform/shared_memory.hpp"

#include <algorithm>
#include <cerrno>
#include <cstddef>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <thread>
#include <string>
#include <vector>

#ifndef _WIN32
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

using namespace basalt::core;

namespace loader_test {

// ---- cross-process shared RAM table (validation harness additions, fork-based) ----
//
// The thread test above cannot cover fd transfer, owner election between processes, or owner death.
// These fork-based cases run REAL separate processes against one share group: (A) three processes
// released through a barrier race the abstract-socket bind, exactly one must own and read; (B) the
// owner dies after handoff but before Ready, the attacher must fall back to a private copy and still
// read the exact bytes; (C) after the owner closes gracefully post-Ready, a live attacher keeps
// serving from the memfd, while a NEW process arriving after the listener is gone becomes a second
// owner with its own copy (the reattachment limit).
#ifndef _WIN32
namespace {
bool proc_touch(const std::string& path) {
    std::FILE* fh = std::fopen(path.c_str(), "wb");
    if (fh == nullptr) return false;
    std::fclose(fh);
    return true;
}
bool proc_wait_file(const std::string& path, int seconds) {
    for (int i = 0; i < seconds * 100; ++i) {
        std::error_code ec;
        if (std::filesystem::exists(path, ec)) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    return false;
}
std::string proc_read_file(const std::string& path) {
    std::ifstream in(path);
    return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}
void proc_write_result(const std::string& path, int attached, uint64_t counted, int ok) {
    std::FILE* fh = std::fopen(path.c_str(), "wb");
    if (fh != nullptr) {
        std::fprintf(fh, "attached=%d counted=%llu ok=%d\n", attached, (unsigned long long) counted, ok);
        std::fclose(fh);
    }
}
int proc_exit_code(pid_t pid) {
    int st = 0;
    while (::waitpid(pid, &st, 0) < 0) {
        if (errno != EINTR) return -1;
    }
    return WIFEXITED(st) ? WEXITSTATUS(st) : -2;
}
bool proc_bytes_ok(const RamTable& t, const TestFile& f, uint64_t off, uint64_t bytes) {
    return t.data() != nullptr && t.bytes() == bytes && std::memcmp(t.data(), f.bytes.data() + off, (size_t) bytes) == 0;
}
// child-side common path: open (owner or attacher), run any queued read, verify, record the outcome
int proc_child_table(const TestFile& f, uint64_t off, uint64_t bytes, const std::string& group,
                     const std::string& result_path, int hold_seconds = 0, const std::string& opened_sig = {}) {
    RamTable t;
    LoadPlan plan;
    std::string err;
    if (!t.open_shared(f.path, off, bytes, RamTable::kNgramPart, plan, group, err, /*defer_attach=*/true)) return 3;
    if (!opened_sig.empty() && !proc_touch(opened_sig)) return 6;   // the owner may die from here on
    if (!t.await_ready(err)) return 6;   // deferred attach: bytes are readable only from here on
    const uint64_t counted = plan.counted();
    const int attached = t.attached() ? 1 : 0;
    if (counted > 0) {
        Loader loader;
        if (!loader.run(plan, err)) return 4;
    }
    const int ok = proc_bytes_ok(t, f, off, bytes) ? 1 : 0;
    proc_write_result(result_path, attached, counted, ok);
    if (hold_seconds > 0) std::this_thread::sleep_for(std::chrono::seconds(hold_seconds));  // listener stays up
    return ok ? 0 : 5;
}
}  // namespace

void ram_table_shared_processes_race(const TestFile& f) {
    const uint64_t off = 4096 * 2, bytes = ((uint64_t) 16 << 20) + 777;
    const std::string group = "loader-test-proc-race-" + std::to_string((unsigned long long) ::getpid());
    int go[2] = {-1, -1};
    check(::pipe(go) == 0, "proc race: barrier pipe");
    if (go[0] < 0) return;
    pid_t kids[3] = {-1, -1, -1};
    std::string results[3];
    for (int i = 0; i < 3; ++i) {
        results[i] = f.path + ".race" + std::to_string(i);
        std::error_code ec;
        std::filesystem::remove(results[i], ec);
        pid_t pid = ::fork();
        if (pid == 0) {
            ::close(go[1]);
            char c = 0;
            if (::read(go[0], &c, 1) != 1) ::_exit(6);
            // Hold the listener well past every attacher's connect window: under load a child descheduled
            // past a short hold would arrive after the close and become a second owner by design.
            ::_exit(proc_child_table(f, off, bytes, group, results[i], 30));
        }
        kids[i] = pid;
    }
    ::close(go[0]);
    const char go_bytes[3] = {'g', 'g', 'g'};
    const ssize_t barrier_written = ::write(go[1], go_bytes, 3);
    (void) barrier_written;
    ::close(go[1]);
    int owners = 0, attachers = 0;
    for (int i = 0; i < 3; ++i) {
        check(kids[i] > 0 && proc_exit_code(kids[i]) == 0, "proc race: child succeeds");
        const std::string r = proc_read_file(results[i]);
        check(r.find("ok=1") != std::string::npos, "proc race: exact bytes in every process");
        if (r.find("attached=0 counted=" + std::to_string(bytes)) != std::string::npos) ++owners;
        if (r.find("attached=1 counted=0") != std::string::npos) ++attachers;
        std::error_code ec;
        std::filesystem::remove(results[i], ec);
    }
    check(owners == 1, "proc race: exactly one owner reads the table");
    check(attachers == 2, "proc race: the other two attach and queue no read");
}

void ram_table_shared_owner_death(const TestFile& f) {
    const uint64_t off = 4096 * 2, bytes = ((uint64_t) 4 << 20) + 777;
    const std::string group = "loader-test-proc-death-" + std::to_string((unsigned long long) ::getpid());
    const std::string sig = f.path + ".sig-opened", result = f.path + ".death-b", sig_att = f.path + ".sig-death-attacher";
    std::error_code ec;
    std::filesystem::remove(sig, ec);
    std::filesystem::remove(sig_att, ec);
    std::filesystem::remove(result, ec);
    pid_t owner = ::fork();
    if (owner == 0) {
        RamTable t;
        LoadPlan plan;
        std::string err;
        if (!t.open_shared(f.path, off, bytes, RamTable::kNgramPart, plan, group, err)) ::_exit(3);
        if (t.attached() || plan.counted() != bytes) ::_exit(4);
        if (!proc_touch(sig)) ::_exit(6);
        // dies once the attacher has opened the group (a fixed sleep would let a slow start arrive after the death
        // and become a second owner by design), after handoff and before Ready: no loader run, no cleanup
        if (!proc_wait_file(sig_att, 120)) ::_exit(6);
        std::this_thread::sleep_for(std::chrono::milliseconds(500));
        ::_exit(9);
    }
    check(owner > 0 && proc_wait_file(sig, 120), "proc death: owner opened and signalled");
    pid_t attacher = ::fork();
    if (attacher == 0) ::_exit(proc_child_table(f, off, bytes, group, result, 0, sig_att));
    // reap the owner first: an unreaped zombie still answers kill(pid, 0), so the attacher's
    // liveness check would wait forever if the parent sat in waitpid(attacher) instead
    check(owner > 0 && proc_exit_code(owner) == 9, "proc death: owner died with its code");
    check(attacher > 0 && proc_exit_code(attacher) == 0, "proc death: attacher still succeeds");
    const std::string r = proc_read_file(result);
    check(r.find("attached=0 counted=0 ") != std::string::npos,
          "proc death: attacher fell back to a private copy inside await_ready");
    check(r.find("ok=1") != std::string::npos, "proc death: fallback bytes are exact");
    std::filesystem::remove(sig, ec);
    std::filesystem::remove(sig_att, ec);
    std::filesystem::remove(result, ec);
}

void ram_table_shared_survivor(const TestFile& f) {
    const uint64_t off = 4096 * 2, bytes = ((uint64_t) 4 << 20) + 777;
    const std::string group = "loader-test-proc-survivor-" + std::to_string((unsigned long long) ::getpid());
    const std::string sig_ready = f.path + ".sig-ready", sig_attached = f.path + ".sig-attached";
    const std::string result_b = f.path + ".survivor-b", result_c = f.path + ".survivor-c";
    std::error_code ec;
    for (const std::string& p : {sig_ready, sig_attached, result_b, result_c}) std::filesystem::remove(p, ec);
    pid_t owner = ::fork();
    if (owner == 0) {
        RamTable t;
        LoadPlan plan;
        std::string err;
        if (!t.open_shared(f.path, off, bytes, RamTable::kNgramPart, plan, group, err)) ::_exit(3);
        if (t.attached() || plan.counted() != bytes) ::_exit(4);
        Loader loader;
        if (!loader.run(plan, err)) ::_exit(4);
        const int ok = proc_bytes_ok(t, f, off, bytes) ? 1 : 0;
        if (!proc_touch(sig_ready)) ::_exit(6);
        (void) proc_wait_file(sig_attached, 120);
        t.close();  // graceful owner unload: listener and its mapping go, pages live on in the attacher
        std::this_thread::sleep_for(std::chrono::seconds(1));
        ::_exit(ok ? 0 : 5);
    }
    check(owner > 0 && proc_wait_file(sig_ready, 120), "proc survivor: owner ready");
    pid_t attacher = ::fork();
    if (attacher == 0) {
        if (!proc_wait_file(sig_ready, 120)) ::_exit(6);
        RamTable t;
        LoadPlan plan;
        std::string err;
        if (!t.open_shared(f.path, off, bytes, RamTable::kNgramPart, plan, group, err)) ::_exit(3);
        if (!t.await_ready(err)) ::_exit(6);
        const uint64_t counted = plan.counted();
        const int attached = t.attached() ? 1 : 0;
        const int ok1 = proc_bytes_ok(t, f, off, bytes) ? 1 : 0;
        if (!proc_touch(sig_attached)) ::_exit(6);
        std::this_thread::sleep_for(std::chrono::seconds(3));  // the owner closes during this
        const int ok2 = proc_bytes_ok(t, f, off, bytes) ? 1 : 0;
        proc_write_result(result_b, attached, counted, ok1 && ok2 ? 1 : 0);
        ::_exit(ok1 && ok2 ? 0 : 5);
    }
    check(attacher > 0 && proc_wait_file(sig_attached, 120), "proc survivor: attacher attached");
    check(owner > 0 && proc_exit_code(owner) == 0, "proc survivor: owner exits cleanly");   // owner closed before exiting
    pid_t late = ::fork();
    if (late == 0) ::_exit(proc_child_table(f, off, bytes, group, result_c));
    check(late > 0 && proc_exit_code(late) == 0, "proc survivor: late process succeeds");
    check(attacher > 0 && proc_exit_code(attacher) == 0, "proc survivor: attacher survives the owner");
    const std::string rb = proc_read_file(result_b);
    check(rb.find("attached=1 counted=0 ok=1") != std::string::npos,
          "proc survivor: attacher served exact bytes before and after the owner closed");
    const std::string rc = proc_read_file(result_c);
    check(rc.find("attached=0 counted=" + std::to_string(bytes)) != std::string::npos,
          "proc survivor: a process arriving after the owner closed makes its own copy (reattachment limit)");
    check(rc.find("ok=1") != std::string::npos, "proc survivor: late copy bytes are exact");
    for (const std::string& p : {sig_ready, sig_attached, result_b, result_c}) std::filesystem::remove(p, ec);
}

// The owner dies and is deliberately NOT reaped while the attacher waits: a zombie still answers
// kill(pid, 0), so liveness must look at the process state, or the attacher waits for the full
// timeout. The attacher child arms an alarm so a hang fails this case in seconds, not 600 s.
void ram_table_shared_owner_zombie(const TestFile& f) {
    const uint64_t off = 4096 * 2, bytes = ((uint64_t) 4 << 20) + 777;
    const std::string group = "loader-test-proc-zombie-" + std::to_string((unsigned long long) ::getpid());
    const std::string sig = f.path + ".sig-zombie-opened", result = f.path + ".zombie-b",
                      sig_att = f.path + ".sig-zombie-attacher";
    std::error_code ec;
    std::filesystem::remove(sig, ec);
    std::filesystem::remove(sig_att, ec);
    std::filesystem::remove(result, ec);
    pid_t owner = ::fork();
    if (owner == 0) {
        RamTable t;
        LoadPlan plan;
        std::string err;
        if (!t.open_shared(f.path, off, bytes, RamTable::kNgramPart, plan, group, err)) ::_exit(3);
        if (t.attached() || plan.counted() != bytes) ::_exit(4);
        if (!proc_touch(sig)) ::_exit(6);
        if (!proc_wait_file(sig_att, 120)) ::_exit(6);   // the attacher has opened the group
        std::this_thread::sleep_for(std::chrono::milliseconds(500));
        ::_exit(9);  // dies before Ready; the parent leaves it as a zombie on purpose
    }
    check(owner > 0 && proc_wait_file(sig, 120), "proc zombie: owner opened and signalled");
    pid_t attacher = ::fork();
    if (attacher == 0) {
        ::alarm(180);
        ::_exit(proc_child_table(f, off, bytes, group, result, 0, sig_att));
    }
    // reap the attacher FIRST: the owner stays an unreaped zombie for the whole wait
    check(attacher > 0 && proc_exit_code(attacher) == 0, "proc zombie: attacher succeeds without a reap");
    check(owner > 0 && proc_exit_code(owner) == 9, "proc zombie: owner died with its code");
    const std::string r = proc_read_file(result);
    check(r.find("attached=0 counted=0 ") != std::string::npos,
          "proc zombie: attacher fell back to a private copy inside await_ready");
    check(r.find("ok=1") != std::string::npos, "proc zombie: fallback bytes are exact");
    std::filesystem::remove(sig, ec);
    std::filesystem::remove(sig_att, ec);
    std::filesystem::remove(result, ec);
}

// The region's socket name is public and has no permissions. Raw sockets stand in for a stranger's process here: one that
// asks the owner for its memory, and one that took the name first and hands out memory of its own.
namespace {
constexpr uid_t kStranger = 65534;

int region_socket(const std::string& key, bool serve) {
    const int s = ::socket(AF_UNIX, SOCK_STREAM, 0);
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::memcpy(addr.sun_path + 1, key.data(), key.size());
    const socklen_t n = (socklen_t) (offsetof(sockaddr_un, sun_path) + 1 + key.size());
    const bool ok = serve ? ::bind(s, reinterpret_cast<sockaddr*>(&addr), n) == 0 && ::listen(s, 4) == 0
                          : ::connect(s, reinterpret_cast<sockaddr*>(&addr), n) == 0;
    if (ok) return s;
    ::close(s);
    return -1;
}
// the descriptor the owner sends over `s`; -1 when it sends none
int region_fd(int s) {
    char tag = 0;
    iovec iov{&tag, 1};
    alignas(cmsghdr) char cbuf[CMSG_SPACE(sizeof(int))] = {};
    msghdr msg{};
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cbuf;
    msg.msg_controllen = sizeof cbuf;
    if (::recvmsg(s, &msg, 0) != 1 || CMSG_FIRSTHDR(&msg) == nullptr) return -1;
    int fd = -1;
    std::memcpy(&fd, CMSG_DATA(CMSG_FIRSTHDR(&msg)), sizeof fd);
    return fd;
}
void send_region_fd(int s, int fd) {
    char tag = 'M';
    iovec iov{&tag, 1};
    alignas(cmsghdr) char cbuf[CMSG_SPACE(sizeof(int))] = {};
    msghdr msg{};
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cbuf;
    msg.msg_controllen = sizeof cbuf;
    cmsghdr* c = CMSG_FIRSTHDR(&msg);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof(int));
    std::memcpy(CMSG_DATA(c), &fd, sizeof fd);
    (void) ::sendmsg(s, &msg, MSG_NOSIGNAL);
}
// a child that takes the name, then sends `bytes` of its own memory to whoever connects
pid_t squat(const std::string& key, uint64_t bytes, uid_t uid) {
    const pid_t pid = ::fork();
    if (pid != 0) return pid;
    ::alarm(60);
    if (uid != ::geteuid() && ::setresuid(uid, uid, uid) != 0) ::_exit(2);
    const int s = region_socket(key, true), fd = ::memfd_create("squat", 0);
    if (s < 0 || fd < 0 || ::ftruncate(fd, (off_t) bytes) != 0) ::_exit(3);
    if (::fork() != 0) ::_exit(0);   // the name is taken; the child left behind serves it
    ::alarm(60);
    const int conn = ::accept(s, nullptr, nullptr);
    if (conn >= 0) send_region_fd(conn, fd);
    ::_exit(0);
}
}  // namespace

void shared_region_strangers() {
    using basalt::platform::SharedMemoryRegion;
    const uint64_t bytes = 1ull << 20;
    const std::string base = "loader-test-stranger-" + std::to_string((unsigned long long) ::getpid());
    const bool root = ::geteuid() == 0;   // only root can run a process as another user
    if (!root) std::printf("shared region: not root, the cases with another user are left out\n");
    {
        const std::string key = base + "-owner";
        auto own = SharedMemoryRegion::open_or_attach(key, bytes);
        check(own != nullptr && own->is_owner(), "shared region: the first process owns it");
        if (own == nullptr) return;
        std::memcpy(own->base(), "weights", 8);
        const auto as_user = [&](uid_t uid) {   // 0: the child got the region's memory, 1: it got none
            const pid_t pid = ::fork();
            if (pid == 0) {
                ::alarm(60);
                if (uid != ::geteuid() && ::setresuid(uid, uid, uid) != 0) ::_exit(2);
                const int s = region_socket(key, false);
                ::_exit(s < 0 ? 3 : region_fd(s) >= 0 ? 0 : 1);
            }
            return proc_exit_code(pid);
        };
        check(as_user(::geteuid()) == 0, "shared region: a process of the same user gets the memory");
        if (root) check(as_user(kStranger) == 1, "shared region: a process of another user gets none");
        const pid_t pid = ::fork();
        if (pid == 0) {
            auto att = SharedMemoryRegion::open_or_attach(key, bytes);
            ::_exit(att != nullptr && !att->is_owner() && std::memcmp(att->base(), "weights", 8) == 0 ? 0 : 1);
        }
        check(proc_exit_code(pid) == 0, "shared region: a second process of the same user attaches");
    }
    const auto attach_to_squatter = [&](const char* name, uint64_t squat_bytes, uid_t uid) {
        const std::string key = base + name;
        check(proc_exit_code(squat(key, squat_bytes, uid)) == 0, "shared region: the name is taken");
        const pid_t pid = ::fork();
        if (pid == 0) {
            ::alarm(60);
            auto att = SharedMemoryRegion::open_or_attach(key, bytes);
            if (att == nullptr) ::_exit(1);
            static_cast<volatile char*>(att->base())[bytes - 1] = 1;   // fatal past the end of a shorter region
            ::_exit(0);
        }
        return proc_exit_code(pid);
    };
    check(attach_to_squatter("-short", 0, ::geteuid()) == 1, "shared region: one shorter than asked for is refused");
    check(attach_to_squatter("-whole", bytes, ::geteuid()) == 0, "shared region: one of the same user and size is taken");
    if (root) check(attach_to_squatter("-other", bytes, kStranger) == 1, "shared region: one of another user is refused");
}
#endif  // !defined(_WIN32)

}  // namespace loader_test

using namespace loader_test;

int main() {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    TestFile f((size_t) 40 << 20 | 777);
#ifndef _WIN32
    ram_table_shared_processes_race(f);
    ram_table_shared_owner_death(f);
    ram_table_shared_survivor(f);
    ram_table_shared_owner_zombie(f);
    shared_region_strangers();
#endif
    std::printf("ram_table_shared_processes_test: %s\n", fails ? "FAIL" : "ok");
    return fails ? 1 : 0;
}

// No setuid bit. Only this helper needs root, never the policy evaluator.
// An empty, inaccessible backing directory prevents early writes to the Data volume.
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <sys/acl.h>
#include <dirent.h>
#include <errno.h>
#include <err.h>
#include <limits.h>
#include <pwd.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void check(int ok, const char *why) {
    if (!ok) errx(2, "%s", why);
}

static int is_mount(const char *path, struct statfs *fs) {
    if (statfs(path, fs)) err(2, "statfs");
    return !strcmp(fs->f_mntonname, path);
}

static void trusted(const char *path, int target) {
    struct stat s;
    if (lstat(path, &s)) err(2, "lstat");
    check(S_ISDIR(s.st_mode) && s.st_uid == 0 &&
          !(s.st_mode & (target ? 07777 : 0022)), "unsafe backing directory or parent");
    acl_t acl = acl_get_file(path, ACL_TYPE_EXTENDED);
    if (acl) {
        acl_entry_t entry;
        check(acl_get_entry(acl, ACL_FIRST_ENTRY, &entry) != 0, "unexpected ACL");
        acl_free(acl);
    } else if (errno != ENOENT) err(2, "acl_get_file");
}

static void ready(const char *path, uid_t uid, uint64_t limit, int owner) {
    struct statfs fs;
    struct stat s;
    check(is_mount(path, &fs) && !strcmp(fs.f_fstypename, "tmpfs"), "tmpfs not mounted");
    unsigned flags = MNT_NOSUID | MNT_NODEV | MNT_NOEXEC;
    check((fs.f_flags & flags) == flags, "missing tmpfs mount flags");
    check(fs.f_blocks && fs.f_bsize && fs.f_blocks <= limit / fs.f_bsize &&
          fs.f_blocks * fs.f_bsize + (uint64_t)getpagesize() >= limit, "unexpected tmpfs capacity");
    if (lstat(path, &s)) err(2, "mounted root");
    check(S_ISDIR(s.st_mode), "not a directory");
    if (owner) check(s.st_uid == uid && (s.st_mode & 07777) == 0700, "tmpfs not ready");
}

int main(int argc, char **argv) {
    check(argc == 5, "usage: di-tmpfs mount|ready PATH USER SIZE_MiB");
    int mount_it = !strcmp(argv[1], "mount");
    check(mount_it || !strcmp(argv[1], "ready"), "unknown operation");
    const char *path = argv[2];
    check(strlen(path) < PATH_MAX && !strncmp(path, "/opt/", 5) && path[5] &&
          !strstr(path, "//") && !strstr(path, "/.") && path[strlen(path)-1] != '/',
          "use a canonical dedicated directory below /opt");
    struct passwd *pw = getpwnam(argv[3]);
    check(pw && pw->pw_uid != 0, "unknown or privileged user");
    uid_t uid = pw->pw_uid;
    gid_t gid = pw->pw_gid;
    char *end;
    unsigned long mb = strtoul(argv[4], &end, 10);
    check(!*end && mb >= 1 && mb <= 1048576, "invalid size in MiB");
    uint64_t limit = (uint64_t)mb * 1024 * 1024;
    if (!mount_it) {
        ready(path, uid, limit, 1);
        return 0;
    }
    check(getuid() == 0 && geteuid() == 0, "mount requires an administrator");
    char parent[PATH_MAX];
    strcpy(parent, path);
    for (char *p = parent + 1; *p; ++p) {
        if (*p != '/') continue;
        *p = 0;
        trusted(parent, 0);
        *p = '/';
    }
    char canonical[PATH_MAX];
    if (mkdir(path, 0000) && errno != EEXIST) err(2, "create mount point");
    check(realpath(path, canonical) && !strcmp(path, canonical), "noncanonical mount point");
    struct statfs fs;
    if (is_mount(path, &fs)) {
        ready(path, uid, limit, 1);
        puts("already-mounted");
        return 0;
    }
    trusted(path, 1);
    DIR *dir = opendir(path);
    if (!dir) err(2, "opendir");
    errno = 0;
    struct dirent *ent;
    while ((ent = readdir(dir)))
        check(!strcmp(ent->d_name, ".") || !strcmp(ent->d_name, ".."), "non-empty backing directory");
    if (errno) err(2, "readdir");
    closedir(dir);
    char bytes[32];
    snprintf(bytes, sizeof bytes, "%llu", (unsigned long long)limit);
    pid_t child = fork();
    if (child < 0) err(2, "fork");
    if (!child) {
        char *const args[] = {"/sbin/mount_tmpfs", "-o", "nosuid,nodev,noexec,nobrowse",
                              "-s", bytes, argv[2], NULL};
        char *const env[] = {"PATH=/usr/bin:/bin:/usr/sbin:/sbin", NULL};
        execve(args[0], args, env);
        _exit(127);
    }
    int status;
    while (waitpid(child, &status, 0) < 0) if (errno != EINTR) err(2, "waitpid");
    check(WIFEXITED(status) && WEXITSTATUS(status) == 0, "mount_tmpfs failed");
    ready(path, uid, limit, 0);
    if (chmod(path, 0700) || chown(path, uid, gid)) err(2, "assign tmpfs owner");
    ready(path, uid, limit, 1);
    puts("mounted");
    return 0;
}

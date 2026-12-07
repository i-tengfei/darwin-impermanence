// Run as a disposable non-login account. No home override or application path injection.
#import <Foundation/Foundation.h>
#include <pwd.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void check(int ok, const char *why) {
    if (!ok) { fprintf(stderr, "FAIL %s (errno %d)\n", why, errno); exit(2); }
}

int main(int argc, char **argv) {
    @autoreleasepool {
        check(argc == 3 && getuid() != 0 && geteuid() == getuid(), "usage: probe USER closed|open");
        struct passwd *pw = getpwuid(getuid());
        check(pw && !strcmp(argv[1], pw->pw_name) && !strncmp(argv[1], "di", 2), "test identity");
        NSString *expected = [@"/Users" stringByAppendingPathComponent:@(argv[1])];
        NSString *account = @(pw->pw_dir);
        check([expected isEqual:account], "account home");
        struct stat entry;
        check(!strcmp(pw->pw_shell, "/usr/bin/false") && !lstat(expected.fileSystemRepresentation, &entry)
              && S_ISDIR(entry.st_mode) && (entry.st_uid == 0 || entry.st_uid == getuid()), "disposable mount required");
        BOOL closed = !strcmp(argv[2], "closed");
        check(closed || !strcmp(argv[2], "open"), "unknown state");
        NSMutableDictionary *paths = [@{
            @"getpwuid":account,
            @"NSHomeDirectory":NSHomeDirectory(),
            @"NSHomeDirectoryForUser":NSHomeDirectoryForUser(@(argv[1])) ?: @"",
            @"FileManager":NSFileManager.defaultManager.homeDirectoryForCurrentUser.path,
            @"tilde":[@"~" stringByExpandingTildeInPath]
        } mutableCopy];
        if (getenv("HOME")) paths[@"HOME"] = @(getenv("HOME"));
        for (NSString *key in paths) {
            NSString *path = paths[key];
            printf("%s %s %s\n", argv[2], key.UTF8String, path.UTF8String);
            check([path isEqual:expected], "unexpected home path");
            NSString *note = [path stringByAppendingPathComponent:@"Documents/note"];
            int fd = open(note.fileSystemRepresentation, O_RDONLY);
            if (closed) {
                check(fd < 0 && (errno == ENOENT || errno == EACCES), "early read");
                NSString *early = [path stringByAppendingPathComponent:@"early"];
                fd = open(early.fileSystemRepresentation, O_WRONLY|O_CREAT|O_EXCL, 0600);
                check(fd < 0 && (errno == ENOENT || errno == EACCES), "early write");
            } else {
                char buf[16] = {0};
                check(fd >= 0 && read(fd, buf, sizeof buf) == 5 && !memcmp(buf,"note\n",5), "retained note");
                close(fd);
            }
        }
        if (!closed) {
            NSString *file = [NSHomeDirectory() stringByAppendingPathComponent:@"app-write"];
            if (!lstat(file.fileSystemRepresentation, &entry)) {
                check(S_ISREG(entry.st_mode) && entry.st_uid == getuid() &&
                      [[NSString stringWithContentsOfFile:file encoding:NSUTF8StringEncoding error:nil]
                       isEqualToString:@"via foundation"], "refuse unrelated file");
            } else {
                check(errno == ENOENT, "unexpected application path");
            }
            check([@"via foundation" writeToFile:file atomically:YES encoding:NSUTF8StringEncoding error:nil],
                  "Foundation atomic write");
            char resolved[PATH_MAX];
            check(realpath(account.fileSystemRepresentation, resolved) != NULL, "realpath");
            check(!strcmp(resolved, account.fileSystemRepresentation), "resolved path changed");
            printf("resolved %s\n", resolved);
        }
        return 0;
    }
}

#define _GNU_SOURCE

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <grp.h>
#include <linux/capability.h>
#include <pwd.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/auxv.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define CONTROL_USER "github-runner-libkrun-control"
#define JOB_USER "github-runner-libkrun-job"
#define WORK_GROUP "github-runner-libkrun-work"
#define WORK_ROOT "/opt/actions-runner-libkrun/_work"
#define JOB_TEMP WORK_ROOT "/job-temp"
#define JOB_HOME WORK_ROOT "/job-home"

extern char **environ;

static volatile sig_atomic_t child_pid = -1;

static void fail(const char *message) {
    dprintf(STDERR_FILENO, "AGI sandbox denied: %s\n", message);
    exit(125);
}

static void fail_errno(const char *message) {
    dprintf(STDERR_FILENO, "AGI sandbox denied: %s: %s\n", message, strerror(errno));
    exit(125);
}

static bool starts_with(const char *value, const char *prefix) {
    return strncmp(value, prefix, strlen(prefix)) == 0;
}

static bool allowed_environment_name(const char *name, size_t length) {
    static const char *const allowed[] = {
        "LC_ALL",
        "LANG",
        "BASELINE_VERSION",
        "SOURCE_COMMIT",
        "SOURCE_SHA256",
        "RUST_TOOLCHAIN",
        "FIRMWARE_SHA256",
        "LIBKRUN_PREFIX",
        "LIBKRUN_SOURCE",
        "LIBKRUN_PATH",
        "LIBKRUNFW_DIR",
        "LIBKRUNFW_PATH",
        "LIBKRUN_PKG_CONFIG_PATH",
        "LIBKRUN_LIBRARY_PATH",
        "CARGO_HOME",
        "RUSTUP_HOME",
        "AGI_JOB_TEMP",
    };

    for (size_t index = 0; index < sizeof(allowed) / sizeof(allowed[0]); index++) {
        if (strlen(allowed[index]) == length && strncmp(name, allowed[index], length) == 0) {
            return true;
        }
    }
    return false;
}

static char **build_environment(void) {
    size_t source_count = 0;
    while (environ[source_count] != NULL) {
        source_count++;
    }

    char **result = calloc(source_count + 10, sizeof(*result));
    if (result == NULL) {
        fail_errno("unable to allocate child environment");
    }

    size_t target = 0;
    for (size_t index = 0; index < source_count; index++) {
        const char *entry = environ[index];
        const char *equals = strchr(entry, '=');
        if (equals == NULL || !allowed_environment_name(entry, (size_t)(equals - entry))) {
            continue;
        }
        result[target] = strdup(entry);
        if (result[target] == NULL) {
            fail_errno("unable to copy child environment");
        }
        target++;
    }

    const char *const fixed[] = {
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME=" JOB_HOME,
        "USER=" JOB_USER,
        "LOGNAME=" JOB_USER,
        "SHELL=/bin/bash",
        "TMPDIR=" JOB_TEMP,
    };
    for (size_t index = 0; index < sizeof(fixed) / sizeof(fixed[0]); index++) {
        result[target] = strdup(fixed[index]);
        if (result[target] == NULL) {
            fail_errno("unable to construct child environment");
        }
        target++;
    }
    const char *pkg_config_path = getenv("LIBKRUN_PKG_CONFIG_PATH");
    const char *library_path = getenv("LIBKRUN_LIBRARY_PATH");
    if (pkg_config_path != NULL &&
        asprintf(&result[target], "PKG_CONFIG_PATH=%s", pkg_config_path) < 0) {
        fail_errno("unable to construct pkg-config environment");
    }
    if (pkg_config_path != NULL) {
        target++;
    }
    if (library_path != NULL &&
        asprintf(&result[target], "LD_LIBRARY_PATH=%s", library_path) < 0) {
        fail_errno("unable to construct library environment");
    }
    if (library_path != NULL) {
        target++;
    }
    result[target] = NULL;
    return result;
}

static void clear_capabilities(void) {
    struct __user_cap_header_struct header = {
        .version = _LINUX_CAPABILITY_VERSION_3,
        .pid = 0,
    };
    struct __user_cap_data_struct data[2] = {{0}};
    if (syscall(SYS_capset, &header, &data) != 0) {
        fail_errno("unable to clear package-process capabilities");
    }
    memset(data, 0, sizeof(data));
    if (syscall(SYS_capget, &header, &data) != 0) {
        fail_errno("unable to verify package-process capabilities");
    }
    if (data[0].effective != 0 || data[0].permitted != 0 || data[0].inheritable != 0 ||
        data[1].effective != 0 || data[1].permitted != 0 || data[1].inheritable != 0) {
        fail("package-process capabilities remain after the drop");
    }
}

static void close_inherited_descriptors(void) {
    if (syscall(SYS_close_range, 3U, UINT32_MAX, 0U) == 0) {
        return;
    }
    if (errno != ENOSYS) {
        fail_errno("unable to close inherited file descriptors");
    }
    long maximum = sysconf(_SC_OPEN_MAX);
    if (maximum < 0 || maximum > 1048576) {
        maximum = 1048576;
    }
    for (int descriptor = 3; descriptor < maximum; descriptor++) {
        close(descriptor);
    }
}

static bool numeric_name(const char *value) {
    if (*value == '\0') {
        return false;
    }
    for (; *value != '\0'; value++) {
        if (!isdigit((unsigned char)*value)) {
            return false;
        }
    }
    return true;
}

static uid_t process_uid(pid_t process) {
    char path[64];
    if (snprintf(path, sizeof(path), "/proc/%ld/status", (long)process) >= (int)sizeof(path)) {
        return (uid_t)-1;
    }
    FILE *status = fopen(path, "re");
    if (status == NULL) {
        return (uid_t)-1;
    }
    char *line = NULL;
    size_t capacity = 0;
    uid_t result = (uid_t)-1;
    while (getline(&line, &capacity, status) >= 0) {
        unsigned long real_uid = 0;
        if (sscanf(line, "Uid:\t%lu", &real_uid) == 1) {
            result = (uid_t)real_uid;
            break;
        }
    }
    free(line);
    fclose(status);
    return result;
}

static bool terminate_job_processes(uid_t job_uid) {
    bool found = false;
    DIR *directory = opendir("/proc");
    if (directory == NULL) {
        fail_errno("unable to inspect package processes");
    }
    struct dirent *entry = NULL;
    while ((entry = readdir(directory)) != NULL) {
        if (!numeric_name(entry->d_name)) {
            continue;
        }
        pid_t process = (pid_t)strtol(entry->d_name, NULL, 10);
        if (process <= 1 || process == getpid() || process_uid(process) != job_uid) {
            continue;
        }
        found = true;
        if (kill(process, SIGKILL) != 0 && errno != ESRCH) {
            closedir(directory);
            fail_errno("unable to terminate a residual package process");
        }
    }
    closedir(directory);
    return found;
}

static void verify_privileged_entry(uid_t control_uid) {
    uid_t real_uid = getuid();
    uid_t effective_uid = geteuid();
    if (real_uid != control_uid || effective_uid != control_uid) {
        dprintf(STDERR_FILENO,
                "AGI sandbox denied: launcher caller is not the trusted "
                "runner-control account (real=%lu effective=%lu expected=%lu)\n",
                (unsigned long)real_uid,
                (unsigned long)effective_uid,
                (unsigned long)control_uid);
        exit(125);
    }
    if (getauxval(AT_SECURE) != 1) {
        fail("launcher did not enter secure-execution mode");
    }

    struct __user_cap_header_struct header = {
        .version = _LINUX_CAPABILITY_VERSION_3,
        .pid = 0,
    };
    struct __user_cap_data_struct data[2] = {{0}};
    if (syscall(SYS_capget, &header, &data) != 0) {
        fail_errno("unable to inspect launcher capabilities");
    }
    uint32_t required = (1U << CAP_KILL) | (1U << CAP_SETGID) |
                        (1U << CAP_SETUID) | (1U << CAP_SYS_PTRACE);
    if ((data[0].effective & required) != required || (data[0].permitted & required) != required) {
        fail("launcher is missing its exact process-isolation capabilities");
    }
}

static void forward_signal(int signal_number) {
    pid_t process = (pid_t)child_pid;
    if (process > 0) {
        kill(-process, SIGKILL);
    }
    (void)signal_number;
}

int main(int argc, char **argv) {
    if (argc < 2 || argv[1][0] != '/') {
        fail("an absolute command path is required");
    }
    if (!starts_with(argv[1], "/usr/bin/") && !starts_with(argv[1], "/bin/") &&
        !starts_with(argv[1], JOB_TEMP "/")) {
        fail("command path is outside the approved execution roots");
    }

    /* getpwnam() reuses static storage, so copy each ID before the next lookup. */
    struct passwd *account = getpwnam(CONTROL_USER);
    if (account == NULL) {
        fail("runner isolation accounts are unavailable");
    }
    uid_t control_uid = account->pw_uid;

    account = getpwnam(JOB_USER);
    if (account == NULL) {
        fail("runner isolation accounts are unavailable");
    }
    uid_t job_uid = account->pw_uid;
    gid_t job_gid = account->pw_gid;

    struct group *work = getgrnam(WORK_GROUP);
    if (work == NULL) {
        fail("runner isolation accounts are unavailable");
    }
    gid_t work_gid = work->gr_gid;

    verify_privileged_entry(control_uid);

    char current_directory[4096];
    if (getcwd(current_directory, sizeof(current_directory)) == NULL) {
        fail_errno("unable to inspect the working directory");
    }
    if (!starts_with(current_directory, WORK_ROOT "/")) {
        fail("working directory is outside the isolated runner work root");
    }

    struct stat temporary_state;
    if (lstat(JOB_TEMP, &temporary_state) != 0 || !S_ISDIR(temporary_state.st_mode) ||
        temporary_state.st_uid != job_uid || temporary_state.st_gid != work_gid ||
        (temporary_state.st_mode & 07777) != 02770) {
        fail("package temporary directory ownership or mode is unsafe");
    }

    char **child_environment = build_environment();
    struct sigaction action = {
        .sa_handler = forward_signal,
    };
    sigemptyset(&action.sa_mask);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGHUP, &action, NULL);

    pid_t process = fork();
    if (process < 0) {
        fail_errno("unable to fork package process");
    }
    if (process == 0) {
        if (setpgid(0, 0) != 0) {
            fail_errno("unable to isolate package process group");
        }
        gid_t groups[2] = {job_gid, work_gid};
        if (setgroups(2, groups) != 0 ||
            setresgid(job_gid, job_gid, job_gid) != 0 ||
            setresuid(job_uid, job_uid, job_uid) != 0) {
            fail_errno("unable to drop to the package account");
        }
        clear_capabilities();
        if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
            fail_errno("unable to set no-new-privileges for package process");
        }
        umask(0007);
        close_inherited_descriptors();
        execve(argv[1], &argv[1], child_environment);
        fail_errno("unable to execute package command");
    }

    child_pid = process;
    setpgid(process, process);
    int status = 0;
    while (waitpid(process, &status, 0) < 0) {
        if (errno != EINTR) {
            fail_errno("unable to wait for package process");
        }
    }
    child_pid = -1;
    kill(-process, SIGKILL);

    for (int attempt = 0; attempt < 50; attempt++) {
        if (!terminate_job_processes(job_uid)) {
            break;
        }
        usleep(100000);
        if (attempt == 49) {
            fail("residual package processes remain after cleanup");
        }
    }

    if (WIFEXITED(status)) {
        return WEXITSTATUS(status);
    }
    if (WIFSIGNALED(status)) {
        return 128 + WTERMSIG(status);
    }
    return 125;
}

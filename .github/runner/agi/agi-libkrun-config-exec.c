#define _GNU_SOURCE

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <pwd.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <unistd.h>

#define CONTROL_USER "github-runner-libkrun-control"
#define INSTALL_DIR "/opt/actions-runner-libkrun"
#define REPOSITORY_URL "https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
#define TOKEN_FILE "/run/agi-libkrun-registration-token"

static void fail(const char *message) {
    dprintf(STDERR_FILENO, "AGI runner configuration denied: %s\n", message);
    exit(125);
}

static void fail_errno(const char *message) {
    dprintf(STDERR_FILENO, "AGI runner configuration denied: %s: %s\n", message, strerror(errno));
    exit(125);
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

static void validate_label(const char *label) {
    static const char prefix[] = "agi-libkrun-";
    if (strncmp(label, prefix, sizeof(prefix) - 1) != 0 ||
        strlen(label) != (sizeof(prefix) - 1) + 40) {
        fail("invalid one-time runner label");
    }
    for (const char *cursor = label + sizeof(prefix) - 1; *cursor != '\0'; cursor++) {
        if (!isxdigit((unsigned char)*cursor) || isupper((unsigned char)*cursor)) {
            fail("runner label must end in a lowercase full commit SHA");
        }
    }
}

static char *read_token(const char *path) {
    struct rlimit core_limit = {
        .rlim_cur = 0,
        .rlim_max = 0,
    };
    if (setrlimit(RLIMIT_CORE, &core_limit) != 0) {
        fail_errno("unable to disable registration-token core dumps");
    }
    if (prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0) {
        fail_errno("unable to protect registration-token process arguments");
    }
    int descriptor = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (descriptor < 0) {
        fail_errno("unable to open registration-token file");
    }
    struct stat state;
    if (fstat(descriptor, &state) != 0) {
        fail_errno("unable to inspect registration-token file");
    }
    if (!S_ISREG(state.st_mode) || state.st_uid != 0 || (state.st_mode & 0777) != 0600) {
        fail("registration-token file ownership or mode is unsafe");
    }

    char token[1024];
    ssize_t length = read(descriptor, token, sizeof(token) - 1);
    if (length < 0) {
        fail_errno("unable to read registration token");
    }
    char extra = '\0';
    if (length == (ssize_t)(sizeof(token) - 1) || read(descriptor, &extra, 1) != 0) {
        fail("registration token is unexpectedly large");
    }
    close(descriptor);
    while (length > 0 && (token[length - 1] == '\n' || token[length - 1] == '\r')) {
        length--;
    }
    if (length < 20) {
        fail("registration token is missing or too short");
    }
    token[length] = '\0';
    for (ssize_t index = 0; index < length; index++) {
        if (isspace((unsigned char)token[index])) {
            fail("registration token contains whitespace");
        }
    }
    char *copy = strdup(token);
    explicit_bzero(token, sizeof(token));
    if (copy == NULL) {
        fail_errno("unable to retain registration token");
    }
    return copy;
}

int main(int argc, char **argv) {
    if (argc != 5 || geteuid() != 0 || getuid() != 0) {
        fail("root must provide token-file, installation, repository, and label arguments");
    }
    if (strcmp(argv[1], TOKEN_FILE) != 0 || strcmp(argv[2], INSTALL_DIR) != 0 ||
        strcmp(argv[3], REPOSITORY_URL) != 0) {
        fail("token, installation, or repository boundary changed");
    }
    validate_label(argv[4]);
    char *token = read_token(argv[1]);

    struct passwd *control = getpwnam(CONTROL_USER);
    if (control == NULL) {
        fail("runner-control account is unavailable");
    }
    if (chdir(INSTALL_DIR) != 0 || initgroups(CONTROL_USER, control->pw_gid) != 0 ||
        setresgid(control->pw_gid, control->pw_gid, control->pw_gid) != 0 ||
        setresuid(control->pw_uid, control->pw_uid, control->pw_uid) != 0) {
        fail_errno("unable to enter the runner-control account");
    }
    if (prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0 ||
        prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        fail_errno("unable to lock runner-configuration privileges");
    }
    close_inherited_descriptors();

    char config_path[] = INSTALL_DIR "/config.sh";
    char *const config_arguments[] = {
        config_path,
        "--unattended",
        "--ephemeral",
        "--disableupdate",
        "--no-default-labels",
        "--replace",
        "--url",
        argv[3],
        "--name",
        argv[4],
        "--labels",
        argv[4],
        "--work",
        "_work",
        NULL,
    };
    char home[] = "HOME=/home/" CONTROL_USER;
    char user[] = "USER=" CONTROL_USER;
    char logname[] = "LOGNAME=" CONTROL_USER;
    char *token_input = NULL;
    if (asprintf(&token_input, "ACTIONS_RUNNER_INPUT_TOKEN=%s", token) < 0) {
        explicit_bzero(token, strlen(token));
        fail_errno("unable to construct protected runner token input");
    }
    char *const environment[] = {
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        home,
        user,
        logname,
        "SHELL=/usr/sbin/nologin",
        token_input,
        NULL,
    };
    execve(config_path, config_arguments, environment);
    explicit_bzero(token, strlen(token));
    explicit_bzero(token_input, strlen(token_input));
    fail_errno("unable to execute runner configuration");
}

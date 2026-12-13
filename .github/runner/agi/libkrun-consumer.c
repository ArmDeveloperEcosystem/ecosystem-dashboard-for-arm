#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/types.h>

#include <libkrun.h>

static void require(int condition, const char *message) {
    if (!condition) {
        fprintf(stderr, "%s\n", message);
        exit(1);
    }
}

int main(int argc, char **argv) {
    require(argc == 2, "expected one root path");
    int32_t first = krun_create_ctx();
    int32_t second = krun_create_ctx();
    require(first >= 0 && second >= 0 && first != second,
            "context creation or isolation failed");
    require(krun_set_vm_config((uint32_t)first, 1, 256) == 0,
            "first VM configuration failed");
    require(krun_set_vm_config((uint32_t)second, 2, 512) == 0,
            "second VM configuration failed");
    require(krun_set_root((uint32_t)first, argv[1]) == 0,
            "root configuration failed");
    require(krun_set_workdir((uint32_t)first, "/") == 0,
            "workdir configuration failed");
    require(krun_disable_implicit_console((uint32_t)first) == 0,
            "console configuration failed");

    require(krun_has_feature(KRUN_FEATURE_INIT_BLOB) == 1,
            "pinned build does not expose its init blob");
    require(krun_has_feature(UINT64_MAX) == -EINVAL,
            "unknown feature was not rejected");
    const uint8_t *init_data = NULL;
    size_t init_length = 0;
    require(krun_get_default_init(&init_data, &init_length) == 0,
            "default init retrieval failed");
    require(init_data != NULL && init_length > 64,
            "default init payload is empty");
    require(init_data[0] == 0x7f && init_data[1] == 'E' &&
            init_data[2] == 'L' && init_data[3] == 'F',
            "default init is not ELF");
    require(init_data[4] == 2 && init_data[5] == 1,
            "default init is not little-endian ELF64");
    uint16_t machine = (uint16_t)init_data[18] |
                       ((uint16_t)init_data[19] << 8);
    require(machine == 183, "default init is not AArch64");
    require(krun_get_default_init(NULL, &init_length) == -EINVAL,
            "null init output was not rejected");

    require(krun_free_ctx((uint32_t)first) == 0,
            "first context cleanup failed");
    require(krun_set_vm_config((uint32_t)first, 1, 256) == -ENOENT,
            "freed context remained usable");
    require(krun_set_vm_config((uint32_t)second, 1, 256) == 0,
            "first cleanup corrupted the second context");
    require(krun_free_ctx((uint32_t)second) == 0,
            "second context cleanup failed");
    puts("LIBKRUN_NATIVE_C_API_OK");
    return 0;
}

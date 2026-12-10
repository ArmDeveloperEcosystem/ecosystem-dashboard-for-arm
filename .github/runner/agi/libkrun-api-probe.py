import ctypes
import errno
import os
from pathlib import Path
import sys
import tempfile


path = Path(os.environ["LIBKRUN_PATH"]).resolve(strict=True)
lib = ctypes.CDLL(str(path))


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


check(str(path) in Path("/proc/self/maps").read_text(), "Pinned library not mapped")
lib.krun_create_ctx.argtypes = []
lib.krun_create_ctx.restype = ctypes.c_int32
lib.krun_free_ctx.argtypes = [ctypes.c_uint32]
lib.krun_free_ctx.restype = ctypes.c_int32
lib.krun_set_vm_config.argtypes = [ctypes.c_uint32, ctypes.c_uint8, ctypes.c_uint32]
lib.krun_set_vm_config.restype = ctypes.c_int32
for symbol in ("krun_set_root", "krun_set_workdir"):
    function = getattr(lib, symbol)
    function.argtypes = [ctypes.c_uint32, ctypes.c_char_p]
    function.restype = ctypes.c_int32


def create():
    context = lib.krun_create_ctx()
    check(context >= 0, "Context creation failed")
    return context


mode = sys.argv[1]
if mode == "lifecycle":
    contexts = [create() for _ in range(64)]
    check(len(set(contexts)) == 64, "Live context IDs collided")
    for context in contexts:
        check(lib.krun_free_ctx(context) == 0, "Context free failed")
        check(lib.krun_free_ctx(context) == -errno.ENOENT, "Double free not rejected")
elif mode in ("configure", "invalid"):
    context = create()
    try:
        if mode == "invalid":
            check(lib.krun_set_vm_config(context, 0, 256) == -errno.EINVAL, "Zero CPUs accepted")
            check(lib.krun_set_vm_config(context, 1, 0) == -errno.EINVAL, "Zero RAM accepted")
        check(lib.krun_set_vm_config(context, 1, 256) == 0, "Valid configuration rejected")
        check(lib.krun_set_vm_config(context, 2, 512) == 0, "Reconfiguration rejected")
        with tempfile.TemporaryDirectory() as root:
            check(lib.krun_set_root(context, os.fsencode(root)) == 0, "Root configuration rejected")
            check(lib.krun_set_workdir(context, b"/") == 0, "Workdir configuration rejected")
    finally:
        check(lib.krun_free_ctx(context) == 0, "Context cleanup failed")
elif mode == "stale":
    live, dead = create(), create()
    check(lib.krun_free_ctx(dead) == 0, "Free failed")
    for context in (dead, 0xFFFFFFFF):
        check(lib.krun_set_vm_config(context, 1, 256) == -errno.ENOENT, "Invalid context accepted")
        check(lib.krun_set_workdir(context, b"/") == -errno.ENOENT, "Invalid workdir context accepted")
    check(lib.krun_set_vm_config(live, 1, 256) == 0, "Other context corrupted")
    check(lib.krun_free_ctx(live) == 0, "Live context cleanup failed")
else:
    raise RuntimeError("Unknown probe mode")

print("LIBKRUN_API_OK " + mode)
print("library/API smoke; guest execution not tested")

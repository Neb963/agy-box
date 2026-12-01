"""Read-only feasibility probe, not proof of Fedora compatibility."""
import fcntl
import json
import os
import shutil
import sys

report = {
    "kvm_device": os.path.exists("/dev/kvm"),
    "kvm_api_version": None,
    "qemu": shutil.which("qemu-system-x86_64") is not None,
    "available_disk_bytes": shutil.disk_usage("/").free,
    "host_memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
}
try:
    fd = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC)
except OSError as error:
    report["kvm_open_errno"] = error.errno
else:
    try:
        report["kvm_api_version"] = fcntl.ioctl(fd, 0xAE00, 0)
        # KVM_CREATE_VM returns a VM fd, no guest is booted.
        vm_fd = fcntl.ioctl(fd, 0xAE01, 0)
        os.close(vm_fd)
        report["kvm_create_vm"] = True
    except OSError as error:
        report["kvm_create_vm"] = False
        report["kvm_ioctl_errno"] = error.errno
    finally:
        os.close(fd)
report["fedora_boot_verified"] = False
print(json.dumps(report, sort_keys=True))

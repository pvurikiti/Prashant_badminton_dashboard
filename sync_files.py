"""Filesystem operations shared by the local synchronization commands."""

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import stat
import time


@contextmanager
def file_lock(path, *, timeout=15):
    """Lock a stable sidecar; leave it in place so waiting processes use the same file."""
    with open(path, "ab") as lock:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout
            while True:
                try:
                    lock.seek(0)
                    # Windows allows locking a range extending beyond end of file.
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                        raise
                    if time.monotonic() >= deadline:
                        raise BlockingIOError(errno.EAGAIN, "Synchronization lock is busy") from error
                    time.sleep(0.05)
        else:
            import fcntl

            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
        # Closing the handle releases either kind of lock, including on exceptions.
        yield


def private_profile_directory():
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if not local_app_data or not Path(local_app_data).is_absolute():
            raise OSError("Windows LocalAppData is unavailable.")
        base = Path(local_app_data).resolve(strict=True)
    else:
        base = Path.home().resolve()
    profile = base / ".badminton-tournamentsoftware"
    repo = Path(__file__).resolve().parent
    if profile == repo or repo in profile.parents or any(
        (parent / ".git").is_file() or (parent / ".git" / "HEAD").is_file()
        for parent in (profile, *profile.parents)
    ):
        raise OSError("The browser profile must live outside a Git checkout.")
    if os.name == "nt":
        ensure_windows_profile(profile)
    else:
        profile.mkdir(mode=0o700, exist_ok=True)
        info = profile.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise OSError("The browser profile must be a private, owner-only directory (mode 0700).")
    return profile


def ensure_windows_profile(profile):
    """Create a protected Windows DACL before the browser can write session data."""
    try:
        import pywintypes
        import win32api
        import win32con
        import win32file
        import win32security
    except ImportError as error:
        raise OSError("Install the Windows browser dependencies from requirements-browser.txt.") from error

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
    finally:
        token.Close()
    sid = win32security.ConvertSidToStringSid(user)
    descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{sid}D:P(A;OICI;FA;;;{sid})", win32security.SDDL_REVISION_1
    )
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = descriptor
    try:
        win32file.CreateDirectory(str(profile), attributes)
    except pywintypes.error as error:
        if error.winerror != 183:  # ERROR_ALREADY_EXISTS
            raise OSError("Could not create the private Windows browser profile.") from error
    info = profile.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("The Windows browser profile must be a real directory without a junction or link.")

    try:
        actual = win32security.GetNamedSecurityInfo(
            str(profile), win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
        )
        acl = actual.GetSecurityDescriptorDacl()
        control, _ = actual.GetSecurityDescriptorControl()
        expected = descriptor.GetSecurityDescriptorDacl()
        if (actual.GetSecurityDescriptorOwner() != user or not control & 0x1000
                or acl is None or acl.GetAceCount() != 1 or acl.GetAce(0) != expected.GetAce(0)):
            raise OSError("The Windows browser profile must have a protected ACL for your account only.")
    except pywintypes.error as error:
        raise OSError("Could not verify the Windows browser profile permissions.") from error

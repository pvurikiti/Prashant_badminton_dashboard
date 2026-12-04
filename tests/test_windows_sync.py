import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sync_files import private_profile_directory
from tournament_browser import local_profile


@unittest.skipUnless(os.name == "nt", "Windows filesystem and ACL tests")
class WindowsProfileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        environment = patch.dict(os.environ, {"LOCALAPPDATA": str(self.base)})
        environment.start()
        self.addCleanup(environment.stop)
        self.profile = self.base / ".badminton-tournamentsoftware"

    def test_refuses_profile_created_with_inherited_permissions(self):
        self.profile.mkdir()
        with self.assertRaisesRegex(OSError, "protected ACL"):
            private_profile_directory()

    def test_refuses_junction(self):
        target = self.base / "outside"
        target.mkdir()
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(self.profile), str(target)],
                       check=True, capture_output=True)
        with self.assertRaisesRegex(OSError, "junction or link"):
            private_profile_directory()

    def test_protected_profile_and_child_acl(self):
        import win32security

        with local_profile() as profile:
            child = profile / "test"
            child.write_text("probe", encoding="utf-8")
            flags = win32security.DACL_SECURITY_INFORMATION | win32security.OWNER_SECURITY_INFORMATION
            profile_security = win32security.GetNamedSecurityInfo(
                str(profile), win32security.SE_FILE_OBJECT, flags
            )
            profile_owner = profile_security.GetSecurityDescriptorOwner()
            for path in (profile, child):
                security = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, flags)
                acl = security.GetSecurityDescriptorDacl()
                self.assertEqual(acl.GetAceCount(), 1)
                # The process token can assign a different owner to a child file.
                # The inherited ACE must grant access to the private profile's owner.
                self.assertEqual(acl.GetAce(0)[2], profile_owner)
            with self.assertRaises(BlockingIOError):
                with local_profile():
                    self.fail("A second browser session acquired the profile lock.")
        self.assertEqual(private_profile_directory(), profile)

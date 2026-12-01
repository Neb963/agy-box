import unittest
from agybox.errors import ManagerError
from agybox.model import new_id
from agybox.terminal import parameters

class TerminalTests(unittest.TestCase):
    def test_fixed_terminal_boundary(self):
        value = new_id()
        self.assertEqual(parameters([value, "shell", "", "normal"]), (value, "shell", "", "normal"))
        self.assertEqual(parameters([value, "shell-32", "repo/subdir", "offline"])[2], "repo/subdir")
        for session, path, mode in [
            ("-x", "", "normal"), ("shell-33", "", "normal"), ("shell;id", "", "normal"),
            ("agy", "", "offline"), ("shell-2", "", "recovery"),
            ("shell", "../host", "normal"), ("shell", "/etc", "normal"),
            ("shell", "repo", "anything")]:
            with self.subTest(session=session, path=path, mode=mode):
                with self.assertRaises(ManagerError):
                    parameters([value, session, path, mode])

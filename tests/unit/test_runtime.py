"""P1b deterministic argument and admission checks."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from agybox.errors import ManagerError
from agybox.model import Box, new_id
from agybox.runtime import (CAPABILITIES, GIB, create_arguments, image_id,
                           require_memory_admission, runtime_name)


class RuntimeTests(unittest.TestCase):
    def test_create_is_fixed_and_no_shell(self):
        box = Box(new_id(), "unsafe ; name", "se-sto-wg-001")
        operation = new_id()
        image = "sha256:" + "a" * 64
        with patch("agybox.runtime._box_directories", return_value=(Path("/root/home"), Path("/root/workspace"))), \
                patch("agybox.runtime.resolver_path", return_value=Path("/root/resolver.conf")):
            args = create_arguments(Path("/root"), box, operation, image)
        self.assertNotIn(box.name, args)
        self.assertEqual(args[args.index("--network") + 1], "none")
        self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")
        self.assertEqual({args[i+1] for i, arg in enumerate(args) if arg == "--cap-add"}, CAPABILITIES)
        self.assertEqual(args[args.index("--memory") + 1], str(2*GIB))
        self.assertEqual(args[args.index("--memory-swap") + 1], str(2*GIB))
        self.assertNotIn("--privileged", args)
        self.assertEqual(args[-1], image)
        self.assertIn(runtime_name(box, operation), args)
        self.assertIn("/root/home:/home/agy:Z", args)
        self.assertIn("/root/workspace:/workspace:Z", args)
        self.assertIn("type=bind,source=/root/resolver.conf,target=/etc/resolv.conf,readonly", args)

    def test_image_id_rejects_options_and_mutable_tags(self):
        for value in ("ubuntu:latest", "--privileged", "sha256:" + "a"*12):
            with self.assertRaises(ManagerError):
                image_id(value)

    def test_memory_reserve_boundary(self):
        require_memory_admission(8*GIB, [2*GIB, 2*GIB], 2*GIB)
        for total, active, candidate in ((8*GIB, [2*GIB, 2*GIB], 2*GIB+1),
                                         (4*GIB, [GIB], 2*GIB),
                                         (2*GIB, [], 1)):
            with self.assertRaises(ManagerError) as cm:
                require_memory_admission(total, active, candidate)
            self.assertEqual(cm.exception.code, "MEMORY_ADMISSION")

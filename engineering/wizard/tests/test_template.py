import os
import pty
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


TEMPLATE = Path(__file__).resolve().parents[1] / "template.sh"


class TerminalStyleTests(unittest.TestCase):
    def run_library(self, failing_capability, *, terminal=True):
        # Load only the library; the example stages open a browser and write secrets.
        library, marker, _ = TEMPLATE.read_text().partition("# STAGES:")
        self.assertTrue(marker)
        with TemporaryDirectory() as directory:
            tput = Path(directory) / "tput"
            tput.write_text(
                '#!/bin/bash\n'
                'if [[ "$1" == colors ]]; then printf "8\\n"\n'
                'elif [[ "$1" == "$WIZARD_TEST_FAIL" ]]; then exit 1\n'
                'else printf "<%s>" "$1"; fi\n'
            )
            tput.chmod(0o755)
            env = dict(os.environ, WIZARD_TEST_FAIL=failing_capability)
            env["PATH"] = directory + os.pathsep + env["PATH"]
            command = ["bash", "-c", library + '\nnote "Wizard initialized"\n']
            if not terminal:
                result = subprocess.run(
                    command, env=env, capture_output=True, text=True, timeout=5
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            master, slave = pty.openpty()
            try:
                result = subprocess.run(
                    command, env=env, stdin=subprocess.DEVNULL,
                    stdout=slave, stderr=subprocess.PIPE, text=True, timeout=5,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return os.read(master, 4096).decode()
            finally:
                os.close(slave)
                os.close(master)

    def test_missing_terminal_styles_do_not_abort(self):
        for capability in ("dim", "bold", "sgr0", "setaf"):
            with self.subTest(capability=capability):
                self.assertIn("Wizard initialized", self.run_library(capability))

    def test_supported_terminal_styles_are_preserved(self):
        output = self.run_library("")
        self.assertIn("<dim>Wizard initialized<sgr0>", output)

    def test_redirected_output_is_plain_text(self):
        self.assertEqual(self.run_library("dim", terminal=False), "  Wizard initialized\n")


if __name__ == "__main__":
    unittest.main()

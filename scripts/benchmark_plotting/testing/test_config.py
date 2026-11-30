import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipelinesteps import config


class ConfigTests(unittest.TestCase):
    def test_yaml_paths_are_relative_to_the_file_and_flags_override(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "c.yaml"
            path.write_text("timing:\n  baseline: {directory: a, label: A}\n  comparison: {directory: b, label: B}\n"
                            "  plots: [rounds]\n  output_dir: out\n")
            yaml_settings = config.parse_yaml(path)
            self.assertEqual(yaml_settings["timing"]["baseline"]["directory"], str(Path(folder).resolve() / "a"))

            command, config_path, overrides = config.parse_flags(
                ["timing", "--config", str(path), "--plots", "change_ci", "--baseline", "/tmp/z"])
            merged = config.merge(yaml_settings, overrides)
        self.assertEqual((command, config_path), ("timing", path))
        self.assertEqual(merged["timing"]["plots"], ["change_ci"])
        self.assertEqual(merged["timing"]["baseline"], {"directory": str(Path("/tmp/z").resolve()), "label": "A"})
        self.assertEqual(merged["timing"]["comparison"]["label"], "B")


if __name__ == "__main__":
    unittest.main()

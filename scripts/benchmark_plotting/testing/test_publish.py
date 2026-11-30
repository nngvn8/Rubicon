import json
import sys
import tempfile
import unittest
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipelinesteps import publish


class PublishTests(unittest.TestCase):
    def test_batch_is_published_with_manifest_and_index(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            name = publish.batch_name(root, "A vs B")
            manifest = {"kind": "timing", "config": {"plots": ["rounds"]}, "notices": ["n<b>"], "inputs": [], "queries": []}
            final = publish.publish(root, name, {"rounds/x_01.png": plt.figure()}, manifest)
            self.assertTrue((final / "rounds/x_01.png").is_file())
            written = json.loads((final / "manifest.json").read_text())
            self.assertEqual((written["batch_id"], written["figures"]), (name, ["rounds/x_01.png"]))
            index = (root / "index.html").read_text()
            self.assertIn("rounds/x_01.png", index)
            self.assertIn("n&lt;b&gt;", index)
            self.assertEqual([p.name for p in root.iterdir() if p.name.startswith(".")], [])

    def test_failed_batch_leaves_no_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(AttributeError):
                publish.publish(root, "x", {"a.png": object()}, {})
            self.assertEqual(list(root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

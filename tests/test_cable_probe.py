import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.cable_probe import find_capture_index, is_virtual_inject, paired_capture_name


DEVICES = [
    {"index": 0, "name": "麦克风 (Realtek Audio)", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0},
    {"index": 1, "name": "CABLE Output (VB-Audio Virtual Cable)", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0},
    {"index": 2, "name": "CABLE Input (VB-Audio Virtual Cable)", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2},
    {"index": 3, "name": "CABLE Output (VB-Audio Virtual Cable)", "hostapi": 2, "max_input_channels": 2, "max_output_channels": 0},
    {"index": 4, "name": "VoiceMeeter Output (VB-Audio Vo", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0},
]


class CableProbeTest(unittest.TestCase):
    def test_inject_names(self):
        self.assertTrue(is_virtual_inject("CABLE Input (VB-Audio Virtual Cable)"))
        self.assertTrue(is_virtual_inject("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)"))
        self.assertFalse(is_virtual_inject("CABLE Output (VB-Audio Virtual Cable)"))
        self.assertFalse(is_virtual_inject("耳机 (Realtek Audio)"))

    def test_pair_name(self):
        self.assertEqual(
            paired_capture_name("CABLE Input (VB-Audio Virtual Cable)"),
            "cable output (vb-audio virtual cable)",
        )
        self.assertIsNone(paired_capture_name("耳机 (Realtek Audio)"))

    def test_prefers_same_hostapi(self):
        self.assertEqual(find_capture_index("CABLE Input (VB-Audio Virtual Cable)", 2, DEVICES), 3)
        self.assertEqual(find_capture_index("CABLE Input (VB-Audio Virtual Cable)", 0, DEVICES), 1)

    def test_truncated_mme_name(self):
        self.assertEqual(find_capture_index("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)", 0, DEVICES), 4)

    def test_not_virtual(self):
        self.assertIsNone(find_capture_index("耳机 (Realtek Audio)", 0, DEVICES))


if __name__ == "__main__":
    unittest.main()

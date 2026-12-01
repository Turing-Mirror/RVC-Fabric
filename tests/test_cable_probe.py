import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.cable_probe import CableProbe, find_capture_index, is_virtual_inject, paired_capture_names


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
            paired_capture_names("CABLE Input (VB-Audio Virtual Cable)"),
            [("cable output (vb-audio virtual cable)", False)],
        )
        self.assertEqual(paired_capture_names("耳机 (Realtek Audio)"), [])

    def test_prefers_same_hostapi(self):
        self.assertEqual(find_capture_index("CABLE Input (VB-Audio Virtual Cable)", 2, DEVICES), 3)
        self.assertEqual(find_capture_index("CABLE Input (VB-Audio Virtual Cable)", 0, DEVICES), 1)

    def test_truncated_mme_name(self):
        self.assertEqual(find_capture_index("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)", 0, DEVICES), 4)

    def test_not_virtual(self):
        self.assertIsNone(find_capture_index("耳机 (Realtek Audio)", 0, DEVICES))

    def test_new_voicemeeter_bus_names(self):
        devices = [
            {"index": 10, "name": "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)", "hostapi": 2, "max_input_channels": 2},
            {"index": 11, "name": "Voicemeeter Out B2 (VB-Audio Voicemeeter AUX VAIO)", "hostapi": 2, "max_input_channels": 2},
            {"index": 12, "name": "Voicemeeter Out B3 (VB-Audio Voicemeeter VAIO3)", "hostapi": 2, "max_input_channels": 2},
        ]
        self.assertEqual(find_capture_index("Voicemeeter Input (VB-Audio Voicemeeter VAIO)", 2, devices), 10)
        self.assertEqual(find_capture_index("Voicemeeter AUX Input (VB-Audio Voicemeeter AUX VAIO)", 2, devices), 11)
        self.assertEqual(find_capture_index("Voicemeeter VAIO3 Input (VB-Audio Voicemeeter VAIO3)", 2, devices), 12)

    def test_exact_name_beats_prefix(self):
        devices = [
            {"index": 1, "name": "CABLE-A Output (VB-Audio Cable A) extra", "hostapi": 0, "max_input_channels": 2},
            {"index": 7, "name": "CABLE-A Output (VB-Audio Cable A)", "hostapi": 0, "max_input_channels": 2},
        ]
        self.assertEqual(find_capture_index("CABLE-A Input (VB-Audio Cable A)", 0, devices), 7)

    def test_longer_name_of_another_line_is_not_taken(self):
        devices = [
            {"index": 5, "name": "CABLE Output (VB-Audio Virtual Cable) #2", "hostapi": 0, "max_input_channels": 2},
        ]
        self.assertIsNone(find_capture_index("CABLE Input (VB-Audio Virtual Cable)", 0, devices))

    def test_old_voicemeeter_names(self):
        devices = [
            {"index": 4, "name": "VoiceMeeter Output (VB-Audio VoiceMeeter VAIO)", "hostapi": 1, "max_input_channels": 2},
        ]
        self.assertEqual(find_capture_index("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)", 1, devices), 4)

    def test_ambiguous_truncated_name_is_skipped(self):
        devices = [
            {"index": 1, "name": "CABLE Output (VB-Audio Virtual ", "hostapi": 0, "max_input_channels": 2},
            {"index": 2, "name": "CABLE Output (VB-Audio Virtual ", "hostapi": 0, "max_input_channels": 2},
        ]
        self.assertIsNone(find_capture_index("CABLE Input (VB-Audio Virtual Cable)", 0, devices))

    def test_start_failure_closes_stream(self):
        closed = []

        class Stream:
            def __init__(self, **kw):
                pass

            def start(self):
                raise RuntimeError("busy")

            def close(self):
                closed.append(True)

        class Sd:
            InputStream = Stream

            @staticmethod
            def query_devices(index):
                return {"name": "CABLE Output", "default_samplerate": 48000, "max_input_channels": 2}

        probe = CableProbe()
        with self.assertRaises(RuntimeError):
            probe.open(Sd, 1)
        self.assertEqual(closed, [True])


if __name__ == "__main__":
    unittest.main()

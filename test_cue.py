import os
import tempfile
import unittest

import cue


class TestWriteCue(unittest.TestCase):
    def write(self, tracks):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.cue")
            cue.write_cue({"TRACKS": tracks}, path)
            with open(path) as f:
                return f.read()

    def test_audio_track_without_index0_gets_preamble(self):
        # e.g. a cue built by ccd2cue() from a CloneCD image whose audio
        # track only has INDEX 1: write_cue must synthesize INDEX 00
        # 150 sectors (2 seconds) before it instead of crashing.
        out = self.write(
            {1: {"MODE": "AUDIO", "FILE": "game.bin",
                 "INDEX": {1: {"STARTSECT": 15000}}}}
        )
        self.assertIn("INDEX 00 03:18:00", out)
        self.assertIn("INDEX 01 03:20:00", out)

    def test_audio_track_with_index0_unchanged(self):
        out = self.write(
            {1: {"MODE": "AUDIO", "FILE": "game.bin",
                 "INDEX": {0: {"STARTSECT": 14850},
                           1: {"STARTSECT": 15000}}}}
        )
        self.assertEqual(out.count("INDEX 00"), 1)
        self.assertIn("INDEX 00 03:18:00", out)


if __name__ == "__main__":
    unittest.main()

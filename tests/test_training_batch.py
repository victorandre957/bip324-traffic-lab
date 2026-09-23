import unittest

from scripts.run_training_captures import block_profile_for


class TrainingBatchTest(unittest.TestCase):
    def test_mixed_profile_rotation_is_stable_when_resumed(self) -> None:
        self.assertEqual(block_profile_for(1, "mixed"), "small")
        self.assertEqual(block_profile_for(2, "mixed"), "medium")
        self.assertEqual(block_profile_for(3, "mixed"), "mainnet-like")
        self.assertEqual(block_profile_for(4, "mixed"), "small")

    def test_explicit_profile_does_not_rotate(self) -> None:
        self.assertEqual(block_profile_for(20, "mainnet-like"), "mainnet-like")


if __name__ == "__main__":
    unittest.main()

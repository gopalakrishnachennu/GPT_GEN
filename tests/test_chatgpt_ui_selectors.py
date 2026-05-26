from __future__ import annotations

import unittest

from src.chatgpt_runner import ChatGPTRunner


class ChatGPTUISelectorTests(unittest.TestCase):
    def test_stop_selector_targets_exact_stop_answering_button(self) -> None:
        self.assertIn("#composer-submit-button", ChatGPTRunner.STOP_SELECTOR)
        self.assertIn('aria-label="Stop answering"', ChatGPTRunner.STOP_SELECTOR)
        self.assertIn('data-testid="stop-button"', ChatGPTRunner.STOP_SELECTOR)

    def test_send_selector_excludes_stop_state(self) -> None:
        self.assertIn("#composer-submit-button", ChatGPTRunner.SEND_SELECTOR)
        self.assertIn(":not", ChatGPTRunner.SEND_SELECTOR)
        self.assertIn('button[aria-label*="Send"]', ChatGPTRunner.SEND_SELECTOR)

    def test_copy_selector_targets_copy_button(self) -> None:
        self.assertIn('button[aria-label="Copy"]', ChatGPTRunner.COPY_SELECTORS)

    def test_reading_documents_pattern(self) -> None:
        self.assertRegex("Reading documents", ChatGPTRunner.READING_DOCUMENTS_RE)


if __name__ == "__main__":
    unittest.main()

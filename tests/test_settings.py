from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from local_agent.settings import (
    StaleConfigError, atomic_json,
    config_digest, defaults, load_settings, set_system_prompt,
)


class SettingsMigrationTests(unittest.TestCase):
    def test_legacy_runtime_settings_are_removed_without_rewriting_prompt(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-settings-migration-') as directory:
            path = Path(directory) / 'settings.json'
            config = defaults()
            config['system_prompt'] = 'Uporabnikov obstoječi prompt.'
            config['max_rounds'] = 24
            config['http_timeout_seconds'] = 30
            atomic_json(path, config)

            loaded = load_settings(path)
            persisted = json.loads(path.read_text())

            self.assertEqual(loaded['system_prompt'], config['system_prompt'])
            self.assertNotIn('max_rounds', persisted)
            self.assertNotIn('http_timeout_seconds', persisted)
            self.assertEqual(loaded['compaction'], config['compaction'])

    def test_system_prompt_save_preserves_other_settings_and_rejects_stale_edits(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-system-prompt-') as directory:
            path = Path(directory) / 'settings.json'
            config = defaults()
            config['compaction']['trigger_percent'] = 73
            atomic_json(path, config)
            original_digest = config_digest(path)

            updated = set_system_prompt(path, 'Odgovori kratko in preveri rezultat.',
                                        expected_digest=original_digest)
            persisted = json.loads(path.read_text())

            self.assertEqual(updated['system_prompt'], 'Odgovori kratko in preveri rezultat.')
            self.assertEqual(persisted['system_prompt'], updated['system_prompt'])
            self.assertEqual(updated['compaction']['trigger_percent'], 73)
            with self.assertRaises(StaleConfigError):
                set_system_prompt(path, 'Stara različica.', expected_digest=original_digest)
            with self.assertRaises(ValueError):
                set_system_prompt(path, '  ', expected_digest=config_digest(path))


if __name__ == '__main__':
    unittest.main()

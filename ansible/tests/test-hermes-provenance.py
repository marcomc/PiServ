"""Exercise the rendered provenance hook against the Hermes v1.1.1 hook payload."""

import os
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jinja2 import Environment


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        template = Path(__file__).resolve().parents[1] / 'roles/hermes_agent/templates/inference-provenance-plugin.py.j2'
        environment = Environment()
        environment.filters['to_json'] = json.dumps
        source = environment.from_string(template.read_text()).render(
            hermes_agent_inference_provenance_default_models=['gpt-6-luna'],
            hermes_agent_inference_provenance_fallback_models=['gpt-6-luna', 'gpt-6.1-terra'],
            hermes_agent_inference_provenance_label='OpenAI',
            hermes_agent_provider='openai-api',
        )
        self.plugin = {}
        exec(compile(source, str(template), 'exec'), self.plugin)

    def test_same_model_distinct_providers(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HERMES_HOME': home}):
            for provider in ('openai-api', 'openai-codex'):
                self.plugin['observe_request']('session', 'turn', provider, 'gpt-6-luna', SimpleNamespace(content='OK', tool_calls=[]))
                result = self.plugin['add_provenance']('OK', 'session', 'gpt-6-luna', 'cli', turn_id='turn')
                self.assertIn(provider, result)
            records = [json.loads(line) for line in (Path(home) / 'audit/inference.jsonl').read_text().splitlines()]
            self.assertEqual([r['provider'] for r in records], ['openai-api', 'openai-codex'])
            self.assertEqual([r['route_reason'] for r in records], ['configured_default', 'fallback_or_operator_selection'])
            self.assertNotIn('OK', str(records))

    def test_unobserved_or_changed_response_is_not_audited(self):
        self.plugin['observe_request']('session', 'turn', 'openai-api', 'gpt-6-luna', SimpleNamespace(content='OK', tool_calls=[]))
        self.assertIsNone(self.plugin['add_provenance']('failure explanation', 'session', 'gpt-6-luna', 'cli', turn_id='turn'))
        self.assertIsNone(self.plugin['add_provenance']('OK', 'session', 'gpt-6-luna', 'cli', turn_id='turn'))


if __name__ == '__main__':
    unittest.main()

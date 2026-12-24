"""Unit tests for the Gemini Live realtime adapter (protocol translation).

Standalone: loads realtime_gemini.py by path so no Open WebUI package
imports (and no API key / network) are needed.

Run: python3 -m unittest backend/test/test_realtime_gemini.py
"""

import base64
import importlib.util
import pathlib
import struct
import unittest

MODULE_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / 'open_webui'
    / 'routers'
    / 'audio'
    / 'realtime_gemini.py'
)
spec = importlib.util.spec_from_file_location('realtime_gemini', MODULE_PATH)
gemini = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gemini)

GeminiLiveAdapter = gemini.GeminiLiveAdapter


def pcm(samples):
    return struct.pack(f'<{len(samples)}h', *samples)


class SetupMessageTest(unittest.TestCase):
    def test_setup_shape_and_model_prefix(self):
        msg = gemini.gemini_setup_message(
            'gemini-3.8-live',
            'Kore',
            'Be brief.',
            [
                {
                    'type': 'function',
                    'name': 'generate_chat_completion',
                    'description': 'delegate',
                    'parameters': {
                        'type': 'object',
                        'properties': {'request': {'type': 'string'}},
                        'required': ['request'],
                        'additionalProperties': False,
                    },
                }
            ],
        )
        setup = msg['setup']
        self.assertEqual(setup['model'], 'models/gemini-3.8-live')
        self.assertEqual(setup['generationConfig']['responseModalities'], ['AUDIO'])
        voice = setup['generationConfig']['speechConfig']['voiceConfig']['prebuiltVoiceConfig']['voiceName']
        self.assertEqual(voice, 'Kore')
        self.assertEqual(setup['systemInstruction']['parts'][0]['text'], 'Be brief.')
        self.assertIn('inputAudioTranscription', setup)
        self.assertIn('outputAudioTranscription', setup)
        decl = setup['tools'][0]['functionDeclarations'][0]
        self.assertEqual(decl['name'], 'generate_chat_completion')
        self.assertEqual(decl['behavior'], 'BLOCKING')
        self.assertNotIn('additionalProperties', decl['parameters'])

    def test_setup_keeps_models_prefix_and_requires_model(self):
        msg = gemini.gemini_setup_message('models/gemini-live-1', '', '', [])
        self.assertEqual(msg['setup']['model'], 'models/gemini-live-1')
        self.assertNotIn('tools', msg['setup'])
        with self.assertRaises(ValueError):
            gemini.gemini_setup_message('', 'Kore', '', [])


class ResamplerTest(unittest.TestCase):
    def test_24k_to_16k_length(self):
        resampler = gemini.PcmResampler()
        out = resampler.process(pcm([1000] * 24000))  # 1 second at 24 kHz
        self.assertAlmostEqual(len(out) // 2, 16000, delta=2)

    def test_streaming_chunks_match_single_shot(self):
        samples = [int(10000 * ((i % 48) / 48 - 0.5)) for i in range(4800)]
        whole = gemini.PcmResampler().process(pcm(samples))
        streamed_resampler = gemini.PcmResampler()
        streamed = b''.join(
            streamed_resampler.process(pcm(samples[i : i + 240])) for i in range(0, len(samples), 240)
        )
        self.assertAlmostEqual(len(streamed), len(whole), delta=4)

    def test_rejects_odd_bytes(self):
        with self.assertRaises(ValueError):
            gemini.PcmResampler().process(b'\x00')


class ClientMessageTest(unittest.TestCase):
    def test_audio_append_resampled_to_16k(self):
        adapter = GeminiLiveAdapter()
        audio = base64.b64encode(pcm([500] * 2400)).decode()
        messages = adapter.client_message({'type': 'input_audio_buffer.append', 'audio': audio})
        blob = messages[0]['realtimeInput']['audio']
        self.assertEqual(blob['mimeType'], 'audio/pcm;rate=16000')
        self.assertAlmostEqual(len(base64.b64decode(blob['data'])) // 2, 1600, delta=2)

    def test_respond_and_truncate_swallowed(self):
        adapter = GeminiLiveAdapter()
        self.assertEqual(adapter.client_message({'type': 'bridge.respond', 'item_id': 'x'}), [])
        self.assertEqual(adapter.client_message({'type': 'bridge.respond', 'call_id': 'y'}), [])
        self.assertEqual(
            adapter.client_message(
                {'type': 'conversation.item.truncate', 'item_id': 'x', 'content_index': 0, 'audio_end_ms': 0}
            ),
            [],
        )
        self.assertEqual(adapter.client_message({'type': 'input_audio_buffer.commit'}), [])

    def test_context_seeds_history_without_reply(self):
        adapter = GeminiLiveAdapter()
        messages = adapter.client_message(
            {
                'type': 'bridge.context',
                'messages': [
                    {'role': 'user', 'content': 'hi'},
                    {'role': 'assistant', 'content': 'hello'},
                ],
            }
        )
        content = messages[0]['clientContent']
        self.assertFalse(content['turnComplete'])
        self.assertEqual([t['role'] for t in content['turns']], ['user', 'model'])


class ProviderEventsTest(unittest.TestCase):
    def test_full_turn_lifecycle(self):
        adapter = GeminiLiveAdapter()
        events = adapter.provider_events(
            {'serverContent': {'inputTranscription': {'text': 'Namaste '}}}
        )
        self.assertEqual(events[0]['type'], 'input_audio_buffer.speech_started')
        item_id = events[0]['item_id']
        adapter.provider_events({'serverContent': {'inputTranscription': {'text': 'bhai'}}})
        audio_b64 = base64.b64encode(pcm([100, -100] * 120)).decode()
        events = adapter.provider_events(
            {
                'serverContent': {
                    'outputTranscription': {'text': 'Namaste!'},
                    'modelTurn': {'parts': [{'inlineData': {'data': audio_b64, 'mimeType': 'audio/pcm;rate=24000'}}]},
                }
            }
        )
        types = [e['type'] for e in events]
        self.assertEqual(
            types,
            [
                'input_audio_buffer.speech_stopped',
                'conversation.item.input_audio_transcription.completed',
                'response.created',
                'response.output_audio_transcript.delta',
                'response.output_audio.delta',
            ],
        )
        completed = events[1]
        self.assertEqual(completed['item_id'], item_id)
        self.assertEqual(completed['transcript'], 'Namaste bhai')
        self.assertEqual(events[2]['response']['metadata'], {'input_item_id': item_id})
        events = adapter.provider_events({'serverContent': {'turnComplete': True}})
        self.assertEqual(
            [e['type'] for e in events],
            ['response.output_audio_transcript.done', 'response.done'],
        )
        self.assertEqual(events[0]['transcript'], 'Namaste!')
        self.assertEqual(events[1]['response']['status'], 'completed')

    def test_interrupted_cancels_response(self):
        adapter = GeminiLiveAdapter()
        adapter.provider_events({'serverContent': {'inputTranscription': {'text': 'ruko'}}})
        adapter.provider_events(
            {'serverContent': {'modelTurn': {'parts': [{'inlineData': {'data': base64.b64encode(pcm([1] * 24)).decode()}}]}}}
        )
        events = adapter.provider_events({'serverContent': {'interrupted': True, 'turnComplete': True}})
        done = [e for e in events if e['type'] == 'response.done']
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]['response']['status'], 'cancelled')

    def test_tool_call_and_result_round_trip(self):
        adapter = GeminiLiveAdapter()
        adapter.provider_events({'serverContent': {'inputTranscription': {'text': 'weather batao'}}})
        events = adapter.provider_events(
            {
                'toolCall': {
                    'functionCalls': [
                        {'id': 'call_1', 'name': 'generate_chat_completion', 'args': {'request': 'weather'}}
                    ]
                }
            }
        )
        item_done = [e for e in events if e['type'] == 'response.output_item.done'][0]
        self.assertEqual(item_done['item']['call_id'], 'call_1')
        self.assertEqual(item_done['item']['name'], 'generate_chat_completion')
        adapter.provider_events({'serverContent': {'turnComplete': True}})
        messages = adapter.client_message(
            {'type': 'bridge.result', 'call_id': 'call_1', 'status': 'completed', 'answer': 'Sunny'}
        )
        response = messages[0]['toolResponse']['functionResponses'][0]
        self.assertEqual(response['id'], 'call_1')
        self.assertEqual(response['name'], 'generate_chat_completion')
        self.assertEqual(response['response']['answer'], 'Sunny')
        # The spoken answer response is linked to the delegation call.
        events = adapter.provider_events(
            {'serverContent': {'outputTranscription': {'text': 'Dhoop hai.'}}}
        )
        created = [e for e in events if e['type'] == 'response.created'][0]
        self.assertEqual(created['response']['metadata'], {'call_id': 'call_1'})

    def test_error_does_not_echo_provider_text(self):
        adapter = GeminiLiveAdapter()
        with self.assertRaises(ValueError) as ctx:
            adapter.provider_events({'error': {'code': 400, 'message': 'key=SECRET prompt text'}})
        self.assertNotIn('SECRET', str(ctx.exception))

    def test_go_away_closes_cleanly(self):
        adapter = GeminiLiveAdapter()
        with self.assertRaises(ValueError):
            adapter.provider_events({'goAway': {'timeLeft': '5s'}})


class BackgroundTaskTest(unittest.TestCase):
    def _tool(self, name):
        return {
            'type': 'function',
            'name': name,
            'description': 'x',
            'parameters': {
                'type': 'object',
                'properties': {'request': {'type': 'string'}},
                'required': ['request'],
                'additionalProperties': False,
            },
        }

    def test_background_tool_is_non_blocking_chat_tool_blocking(self):
        msg = gemini.gemini_setup_message(
            'gemini-3.8-live',
            'Kore',
            '',
            [self._tool('generate_chat_completion'), self._tool('start_background_task')],
        )
        declarations = msg['setup']['tools'][0]['functionDeclarations']
        behaviors = {d['name']: d['behavior'] for d in declarations}
        self.assertEqual(behaviors['generate_chat_completion'], 'BLOCKING')
        self.assertEqual(behaviors['start_background_task'], 'NON_BLOCKING')

    def test_started_acknowledgement_scheduled_when_idle(self):
        adapter = GeminiLiveAdapter()
        events = adapter.provider_events(
            {
                'toolCall': {
                    'functionCalls': [
                        {'id': 'bg_1', 'name': 'start_background_task', 'args': {'request': 'poster banao'}}
                    ]
                }
            }
        )
        item_done = [e for e in events if e['type'] == 'response.output_item.done'][0]
        self.assertEqual(item_done['item']['name'], 'start_background_task')
        messages = adapter.client_message(
            {'type': 'bridge.result', 'call_id': 'bg_1', 'status': 'started', 'answer': 'started'}
        )
        response = messages[0]['toolResponse']['functionResponses'][0]
        self.assertEqual(response['name'], 'start_background_task')
        self.assertEqual(response['response']['status'], 'started')
        self.assertEqual(response['scheduling'], 'WHEN_IDLE')

    def test_completion_status_becomes_realtime_text(self):
        adapter = GeminiLiveAdapter()
        messages = adapter.client_message(
            {
                'type': 'bridge.status',
                'status': 'background_done',
                'text': "Say this briefly in the user's language: task finished",
            }
        )
        self.assertEqual(messages[0]['realtimeInput']['text'].endswith('task finished'), True)


if __name__ == '__main__':
    unittest.main()

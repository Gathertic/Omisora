"""Google Gemini Live adapter for Open WebUI Realtime voice calls.

The browser bridge speaks OpenAI-Realtime-style events (24 kHz PCM16 both
ways). Gemini Live speaks its own JSON protocol over the
BidiGenerateContent WebSocket (``setup`` / ``realtimeInput`` /
``serverContent``), takes 16 kHz PCM16 input and returns 24 kHz PCM16
output, and auto-responds via server VAD instead of waiting for a
``response.create``. This module translates between the two dialects so
the browser call UI, chat-history saving and interruption UI stay
untouched. It is deliberately free of Open WebUI imports so the protocol
translation can be unit-tested in isolation.

The Gemini API key is only ever placed in the upstream WebSocket URL by
the caller; nothing in this module logs or echoes it.
"""

import base64
import json
import struct

GEMINI_LIVE_WS_URL = (
    'wss://generativelanguage.googleapis.com/ws/'
    'google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent'
)

BRIDGE_SAMPLE_RATE = 24000
GEMINI_INPUT_SAMPLE_RATE = 16000


class PcmResampler:
    """Streaming linear resampler for mono PCM16 little-endian audio.

    Keeps fractional phase and the last sample across chunks so chunk
    boundaries do not click. 24 kHz -> 16 kHz is a 2/3 ratio.
    """

    def __init__(self, source_rate: int = BRIDGE_SAMPLE_RATE, target_rate: int = GEMINI_INPUT_SAMPLE_RATE):
        if source_rate <= 0 or target_rate <= 0:
            raise ValueError('Sample rates must be positive')
        self.step = source_rate / target_rate
        self._position = 0.0  # next output sample position within the buffered input
        self._buffer: list[int] = []

    def process(self, pcm: bytes) -> bytes:
        if len(pcm) % 2:
            raise ValueError('Invalid PCM16 audio')
        if not pcm:
            return b''
        samples = list(struct.unpack(f'<{len(pcm) // 2}h', pcm))
        self._buffer.extend(samples)
        out: list[int] = []
        # Need one sample past the interpolation point; keep the tail buffered.
        while self._position + 1 < len(self._buffer):
            index = int(self._position)
            fraction = self._position - index
            value = self._buffer[index] * (1 - fraction) + self._buffer[index + 1] * fraction
            out.append(max(-32768, min(32767, round(value))))
            self._position += self.step
        consumed = int(self._position)
        if consumed:
            del self._buffer[:consumed]
            self._position -= consumed
        return struct.pack(f'<{len(out)}h', *out) if out else b''


def _function_declarations(tools: list[dict]) -> list[dict]:
    """Convert OpenAI-style function tools to Gemini function declarations."""
    declarations = []
    for tool in tools or []:
        if not isinstance(tool, dict) or tool.get('type') != 'function' or not tool.get('name'):
            continue
        parameters = tool.get('parameters') or {'type': 'object', 'properties': {}}
        # Gemini's schema dialect rejects additionalProperties.
        parameters = {k: v for k, v in parameters.items() if k != 'additionalProperties'}
        declarations.append(
            {
                'name': tool['name'],
                'description': tool.get('description', ''),
                'parameters': parameters,
                # Chat delegation is synchronous: the model waits for the
                # result instead of talking over it. Background tasks are
                # NON_BLOCKING so the conversation continues while they run;
                # completion is announced later via bridge.status text.
                'behavior': 'NON_BLOCKING' if tool['name'] == 'start_background_task' else 'BLOCKING',
            }
        )
    return declarations


def gemini_setup_message(model: str, voice: str, instructions: str, tools: list[dict]) -> dict:
    """Build the first BidiGenerateContent message (``setup``)."""
    model = (model or '').strip()
    if not model:
        raise ValueError('Configure the Realtime model')
    if not model.startswith('models/'):
        model = f'models/{model}'
    setup: dict = {
        'model': model,
        'generationConfig': {
            'responseModalities': ['AUDIO'],
            'speechConfig': {
                'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': (voice or 'Kore').strip() or 'Kore'}}
            },
        },
        'inputAudioTranscription': {},
        'outputAudioTranscription': {},
    }
    if instructions:
        setup['systemInstruction'] = {'parts': [{'text': instructions}]}
    declarations = _function_declarations(tools)
    if declarations:
        setup['tools'] = [{'functionDeclarations': declarations}]
    return {'setup': setup}


class GeminiLiveAdapter:
    """Stateful translation between bridge events and Gemini Live messages.

    Client -> provider: ``client_message(event)`` returns a list of Gemini
    messages to send upstream (possibly empty when the command is swallowed,
    e.g. ``bridge.respond`` because Gemini auto-responds).

    Provider -> client: ``provider_events(message)`` returns a list of
    bridge events to send to the browser, synthesizing the OpenAI-style
    lifecycle (speech_started, transcription.completed, response.created,
    output_audio.delta, output_audio_transcript.delta/done,
    output_item.done for function calls, response.done).
    """

    def __init__(self):
        self._resampler = PcmResampler()
        self._counter = 0
        # Current user input turn.
        self._input_item_id: str | None = None
        self._input_text = ''
        self._input_flushed = True
        # Current model response turn.
        self._response_id: str | None = None
        self._response_item_id: str | None = None
        self._output_text = ''
        self._response_cancelled = False
        self._suppress_audio = False
        # Linkage for response metadata.
        self._pending_input_item_id: str | None = None
        self._pending_call_id: str | None = None
        self._pending_status: str | None = None
        # Gemini tool calls awaiting a bridge result: call_id -> function name.
        self._tool_calls: dict[str, str] = {}
        self._context_sent = False
        self._queued_context: list[dict] | None = None
        self.session_handle: str | None = None

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f'{prefix}_{self._counter}'

    # ------------------------------------------------------------------
    # Client (bridge) -> Gemini
    # ------------------------------------------------------------------
    def client_message(self, event: dict) -> list[dict]:
        kind = event.get('type')
        if kind == 'input_audio_buffer.append':
            pcm = base64.b64decode(event['audio'], validate=True)
            resampled = self._resampler.process(pcm)
            if not resampled:
                return []
            return [
                {
                    'realtimeInput': {
                        'audio': {
                            'data': base64.b64encode(resampled).decode('ascii'),
                            'mimeType': f'audio/pcm;rate={GEMINI_INPUT_SAMPLE_RATE}',
                        }
                    }
                }
            ]
        if kind in {'input_audio_buffer.commit', 'input_audio_buffer.clear'}:
            # Gemini server VAD owns turn detection; nothing to commit/clear.
            return []
        if kind == 'response.cancel':
            # Gemini has no explicit cancel; user speech interrupts via VAD.
            # Suppress further audio for this response locally.
            if self._response_id and event.get('response_id') == self._response_id:
                self._response_cancelled = True
                self._suppress_audio = True
            return []
        if kind == 'conversation.item.truncate':
            # No Gemini equivalent; history trimming is a no-op.
            return []
        if kind == 'bridge.context':
            messages = event.get('messages') or []
            if self._response_id:
                self._queued_context = messages
                return []
            return [self._context_message(messages)]
        if kind == 'bridge.result':
            call_id = event['call_id']
            name = self._tool_calls.pop(call_id, 'generate_chat_completion')
            self._pending_call_id = call_id
            function_response = {
                'id': call_id,
                'name': name,
                'response': {'status': event['status'], 'answer': event['answer']},
            }
            if event['status'] == 'started':
                # Background task acknowledgement: let the model confirm at
                # the next idle moment instead of interrupting speech.
                function_response['scheduling'] = 'WHEN_IDLE'
            return [{'toolResponse': {'functionResponses': [function_response]}}]
        if kind == 'bridge.animation.result':
            call_id = event['call_id']
            name = self._tool_calls.pop(call_id, 'play_animation')
            return [
                {
                    'toolResponse': {
                        'functionResponses': [
                            {'id': call_id, 'name': name, 'response': {'status': event['status']}}
                        ]
                    }
                }
            ]
        if kind in {'bridge.respond', 'bridge.animation.respond'}:
            # Gemini auto-responds (after speech / after toolResponse).
            return []
        if kind == 'bridge.status':
            self._pending_status = event['status']
            return [{'realtimeInput': {'text': event.get('text', '')}}] if event.get('text') else []
        raise ValueError('Unsupported call command')

    def _context_message(self, messages: list[dict]) -> dict:
        self._context_sent = True
        turns = []
        for message in messages:
            role = 'model' if message.get('role') == 'assistant' else 'user'
            content = message.get('content') or ''
            if content:
                turns.append({'role': role, 'parts': [{'text': content}]})
        if not turns:
            turns = [{'role': 'user', 'parts': [{'text': '(no prior chat context)'}]}]
        # turnComplete False seeds history without triggering a reply.
        return {'clientContent': {'turns': turns, 'turnComplete': False}}

    # ------------------------------------------------------------------
    # Gemini -> client (bridge)
    # ------------------------------------------------------------------
    def provider_events(self, message: dict) -> list[dict]:
        if not isinstance(message, dict):
            raise ValueError('Invalid provider event')
        if 'error' in message:
            # Never echo provider error text (may contain prompts/credentials).
            raise ValueError('Voice provider rejected a request')
        if 'sessionResumptionUpdate' in message:
            update = message.get('sessionResumptionUpdate') or {}
            if update.get('resumable') and update.get('newHandle'):
                self.session_handle = update['newHandle']
            return []
        if 'goAway' in message:
            # Planned connection reset. Without seamless resume the call
            # ends cleanly and the user starts a new one.
            raise ValueError('Voice provider connection closed')
        events: list[dict] = []
        if 'toolCall' in message:
            for call in (message.get('toolCall') or {}).get('functionCalls') or []:
                events.extend(self._tool_call_events(call))
            return events
        if 'toolCallCancellation' in message:
            for call_id in (message.get('toolCallCancellation') or {}).get('ids') or []:
                self._tool_calls.pop(call_id, None)
            return []
        content = message.get('serverContent')
        if not isinstance(content, dict):
            return []
        input_transcription = content.get('inputTranscription') or {}
        if input_transcription.get('text'):
            events.extend(self._input_transcription(input_transcription['text']))
        output_transcription = content.get('outputTranscription') or {}
        if output_transcription.get('text'):
            events.extend(self._ensure_response())
            if not self._suppress_audio:
                self._output_text += output_transcription['text']
                events.append(
                    {
                        'type': 'response.output_audio_transcript.delta',
                        'response_id': self._response_id,
                        'item_id': self._response_item_id,
                        'content_index': 0,
                        'delta': output_transcription['text'],
                    }
                )
        model_turn = content.get('modelTurn') or {}
        for part in model_turn.get('parts') or []:
            inline = part.get('inlineData') or {}
            if inline.get('data'):
                events.extend(self._ensure_response())
                if not self._suppress_audio:
                    events.append(
                        {
                            'type': 'response.output_audio.delta',
                            'response_id': self._response_id,
                            'item_id': self._response_item_id,
                            'content_index': 0,
                            'delta': inline['data'],
                        }
                    )
            elif part.get('functionCall'):
                events.extend(self._tool_call_events(part['functionCall']))
        if content.get('interrupted'):
            events.extend(self._finish_response(cancelled=True))
        if content.get('turnComplete'):
            events.extend(self._finish_response(cancelled=self._response_cancelled))
            events.extend(self._flush_input())
            if self._queued_context is not None:
                # Context updates are applied between turns only; the caller
                # sends these upstream via take_queued_context().
                pass
        return events

    def take_queued_context(self) -> dict | None:
        """Return a queued context update once no response is active."""
        if self._queued_context is None or self._response_id:
            return None
        messages, self._queued_context = self._queued_context, None
        return self._context_message(messages)

    def _input_transcription(self, text: str) -> list[dict]:
        events = []
        if self._input_flushed:
            self._input_item_id = self._next_id('item_input')
            self._input_text = ''
            self._input_flushed = False
            events.append({'type': 'input_audio_buffer.speech_started', 'item_id': self._input_item_id})
        self._input_text += text
        return events

    def _flush_input(self) -> list[dict]:
        if self._input_flushed or not self._input_item_id:
            return []
        item_id, text = self._input_item_id, self._input_text.strip()
        self._input_flushed = True
        self._input_item_id = None
        self._input_text = ''
        events = [{'type': 'input_audio_buffer.speech_stopped', 'item_id': item_id}]
        if text:
            self._pending_input_item_id = item_id
            events.append(
                {
                    'type': 'conversation.item.input_audio_transcription.completed',
                    'item_id': item_id,
                    'transcript': text,
                }
            )
        else:
            events.append(
                {'type': 'conversation.item.input_audio_transcription.failed', 'item_id': item_id}
            )
        return events

    def _ensure_response(self) -> list[dict]:
        if self._response_id:
            return []
        events = self._flush_input()
        self._response_id = self._next_id('resp')
        self._response_item_id = self._next_id('item_output')
        self._output_text = ''
        self._response_cancelled = False
        self._suppress_audio = False
        metadata: dict = {}
        if self._pending_status:
            metadata['status'] = self._pending_status
            self._pending_status = None
        elif self._pending_call_id:
            metadata['call_id'] = self._pending_call_id
            self._pending_call_id = None
        elif self._pending_input_item_id:
            metadata['input_item_id'] = self._pending_input_item_id
        self._pending_input_item_id = None
        events.append(
            {
                'type': 'response.created',
                'response': {'id': self._response_id, 'status': 'in_progress', 'metadata': metadata},
            }
        )
        return events

    def _finish_response(self, cancelled: bool = False) -> list[dict]:
        if not self._response_id:
            return []
        events = []
        if self._output_text and not self._suppress_audio:
            events.append(
                {
                    'type': 'response.output_audio_transcript.done',
                    'response_id': self._response_id,
                    'item_id': self._response_item_id,
                    'content_index': 0,
                    'transcript': self._output_text,
                }
            )
        events.append(
            {
                'type': 'response.done',
                'response': {
                    'id': self._response_id,
                    'status': 'cancelled' if cancelled else 'completed',
                    'metadata': {},
                },
            }
        )
        self._response_id = None
        self._response_item_id = None
        self._output_text = ''
        self._response_cancelled = False
        self._suppress_audio = False
        return events

    def _tool_call_events(self, call: dict) -> list[dict]:
        events = self._ensure_response()
        call_id = call.get('id') or self._next_id('call')
        name = call.get('name') or ''
        args = call.get('args') or {}
        self._tool_calls[call_id] = name
        events.append(
            {
                'type': 'response.output_item.done',
                'response_id': self._response_id,
                'item': {
                    'type': 'function_call',
                    'status': 'completed',
                    'name': name,
                    'call_id': call_id,
                    'arguments': json.dumps(args),
                },
            }
        )
        return events

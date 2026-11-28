"""Tool-free PSR over the privacy-confirmed OpenAI-compatible relay.

This is a distinct transport profile, not a qualification of native equivalence.
The native client owns the unchanged prompt and conservative context estimate.
"""
import json
import re
import time

from api_client import ClientError, RelayClient, privacy_destination
from psr_model import OllamaClient, SCHEMA, parse_json


class ApiPSRClient:
    def __init__(self, base_url, model, timeout=180, num_ctx=8192,
                 num_predict=1400, *, key, allow_relay=False):
        try:
            parts = privacy_destination(base_url)
        except ClientError:
            raise ValueError('api_invalid_destination') from None
        # Consent is evaluated before the credential is inspected or any I/O.
        if parts.scheme == 'https' and allow_relay is not True:
            raise ValueError('api_relay_consent_required')
        if type(num_ctx) is not int or not 512 <= num_ctx <= 16384:
            raise ValueError('invalid_api_profile')
        try:
            self._native = OllamaClient('http://127.0.0.1:11434', model,
                                        timeout=timeout, num_ctx=num_ctx,
                                        num_predict=num_predict)
        except ValueError:
            raise ValueError('invalid_api_profile') from None
        try:
            self._relay = RelayClient(base_url, key, timeout=timeout, require_privacy=True)
        except ClientError:
            raise ValueError('api_invalid_configuration') from None
        self.base_url, self.model = base_url, model

    def profile(self):
        return {**self._native.profile(), 'base_url': self.base_url,
                'transport': 'openai', 'tool_free': True}

    def context_budget(self, events):
        return self._native.context_budget(events)

    def validate_context(self, events):
        return self._native.validate_context(events)

    def infer(self, events):
        self.validate_context(events)
        native = self._native._build_payload(events)
        body = json.dumps({'model': self.model, 'messages': native['messages'],
            'response_format': {'type': 'json_schema', 'json_schema': {
                'name': 'psr', 'strict': True, 'schema': SCHEMA}},
            'max_tokens': self._native.num_predict, 'temperature': 0, 'seed': 17,
            'think': False, 'keep_alive': 0, 'num_ctx': self._native.num_ctx},
            ensure_ascii=False, allow_nan=False).encode('utf-8')
        started = time.monotonic()
        try:
            envelope = self._relay._request('POST', '/chat/completions', body)
        except ClientError as error:
            code = error.code
            if (type(code) is str and len(code) == 8 and code.startswith('http_')
                    and code[5:].isascii() and code[5:].isdigit()):
                safe = 'api_' + code
            else:
                safe = {'transport_error': 'api_transport_failure',
                        'timeout': 'api_inference_deadline',
                        'privacy_confirmation_missing': 'api_privacy_confirmation_missing',
                        'invalid_json': 'api_invalid_response',
                        'invalid_schema': 'api_invalid_response',
                        'response_too_large': 'api_response_too_large',
                        'api_error': 'api_error',
                        'capacity_busy': 'api_capacity_busy'}.get(code, 'api_transport_failure')
            raise ValueError(safe) from None
        choices = envelope.get('choices')
        if (envelope.get('model') != self.model or type(choices) is not list
                or len(choices) != 1 or type(choices[0]) is not dict
                or choices[0].get('finish_reason') != 'stop'):
            raise ValueError('api_invalid_response')
        message = choices[0].get('message')
        if (type(message) is not dict or message.get('role') != 'assistant'
                or any(name in message for name in ('tool_call', 'tool_calls', 'function_call'))
                or type(message.get('content')) is not str):
            raise ValueError('api_invalid_response')
        try:
            payload = parse_json(message['content'])
            # parse_json rejects constants/duplicate fields. Also reject finite
            # JSON literals whose exponent overflows Python's float range.
            json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise ValueError('api_invalid_content') from None
        usage = envelope.get('usage')
        usage = usage if type(usage) is dict else {}
        counts = {}
        for target, source in (('prompt_tokens', 'prompt_tokens'),
                               ('generated_tokens', 'completion_tokens')):
            value = usage.get(source)
            counts[target] = value if type(value) is int and 0 <= value <= 2**31 else None
        metadata = {}
        # Only short identifiers, never URLs, free text, nested metadata or a
        # reflected credential. These observations do NOT change the profile.
        for name in ('transport', 'resolved_backend'):
            value = envelope.get(name)
            if (type(value) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value)
                    and self._relay._key not in value):
                metadata[name] = value
        overrides = envelope.get('runtime_overrides')
        bounds = {'num_ctx': (512, 16384), 'num_predict': (1, 4096),
                  'max_tokens': (1, 4096), 'temperature': (0, 0),
                  'seed': (17, 17), 'keep_alive': (0, 0)}
        if type(overrides) is dict and len(overrides) <= len(bounds) + 1:
            safe = {}
            for name, value in overrides.items():
                if name == 'think' and value is False:
                    safe[name] = value
                elif (name in bounds and type(value) is int
                      and bounds[name][0] <= value <= bounds[name][1]):
                    safe[name] = value
                else:
                    break
            else:
                metadata['runtime_overrides'] = safe
        return {'payload': payload, 'elapsed_seconds': time.monotonic() - started,
                **counts, 'profile': self.profile(), **metadata}

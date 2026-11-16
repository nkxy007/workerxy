"""Bounded, content-free feedback for the final dispatched model request."""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import sqlite3
from contextlib import closing, contextmanager
from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from importlib.metadata import version, PackageNotFoundError
from functools import lru_cache

from langchain_core.messages import AIMessage, AIMessageChunk

MIN_SAMPLES = 5
MAX_SAMPLES = 32
MAX_PROFILES = 512
MAX_UPLIFT = .25
SCHEMA = '''
CREATE TABLE IF NOT EXISTS context_usage_samples (
 sample_id TEXT PRIMARY KEY, scope_hash TEXT NOT NULL, thread_hash TEXT NOT NULL,
 profile_hash TEXT NOT NULL, base_input INTEGER NOT NULL, calibrated_input INTEGER NOT NULL,
 reported_input INTEGER, status TEXT NOT NULL, source TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS context_usage_profile ON context_usage_samples(scope_hash,profile_hash,recorded_at);
CREATE INDEX IF NOT EXISTS context_usage_thread ON context_usage_samples(thread_hash);
'''
PROVIDERS = {'openai','anthropic','google_genai','groq','cerebras','deepseek','xai',
    'ollama','airgap','llm_proxy'}


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _count(value):
    return value if type(value) is int and 0 <= value <= 1_000_000_000 else None


def _final_message(response):
    if isinstance(response, AIMessage) and not isinstance(response, AIMessageChunk):
        return response
    messages = getattr(response, 'result', None)
    if isinstance(messages, (list,tuple)) and len(messages) == 1:
        message = messages[0]
        if isinstance(message, AIMessage) and not isinstance(message, AIMessageChunk):
            return message
    return None


def input_usage(response, provider):
    """Prefer normalized usage; raw Anthropic cache parts are added exactly once."""
    message = _final_message(response)
    if message is None:
        return None, 'missing_usage', 'none'
    metadata = message.response_metadata or {}
    candidates = []
    normalized = message.usage_metadata
    if normalized:
        value = _count(normalized.get('input_tokens'))
        if value is None:
            return None, 'invalid_usage', 'normalized'
        candidates.append((value, 'normalized'))
    for name in ('token_usage','usage','usage_metadata','usageMetadata'):
        raw = metadata.get(name)
        if not isinstance(raw, Mapping):
            continue
        value, source = None, 'raw'
        if 'prompt_tokens' in raw:
            value, source = _count(raw['prompt_tokens']), 'prompt_tokens'
        elif provider == 'anthropic' and 'input_tokens' in raw:
            parts = [_count(raw.get(key,0)) for key in (
                'input_tokens','cache_creation_input_tokens','cache_read_input_tokens')]
            value = sum(parts) if all(part is not None for part in parts) else None
            source = 'anthropic_cache_total'
        elif 'input_tokens' in raw:
            value, source = _count(raw['input_tokens']), 'input_tokens'
        elif provider == 'google_genai':
            key = 'promptTokenCount' if 'promptTokenCount' in raw else 'prompt_token_count'
            value, source = _count(raw.get(key)), 'google_prompt_total'
        else:
            continue
        if value is None:
            return None, 'invalid_usage', source
        candidates.append((value,source))
    if provider == 'ollama' and 'prompt_eval_count' in metadata:
        value = _count(metadata['prompt_eval_count'])
        if value is None:
            return None, 'invalid_usage', 'ollama_prompt'
        candidates.append((value,'ollama_prompt'))
    if not candidates:
        return None, 'missing_usage', 'none'
    if len({item[0] for item in candidates}) != 1:
        return None, 'conflicting_usage', 'conflict'
    if not candidates[0][0]:
        return None, 'missing_usage', 'none'
    return candidates[0][0], 'matched', candidates[0][1]


def _tools(tools):
    result = []
    for tool in tools or []:
        if isinstance(tool, Mapping):
            result.append(dict(tool))
        else:
            schema = getattr(tool, 'args_schema', None)
            if callable(getattr(schema, 'model_json_schema', None)):
                schema = schema.model_json_schema()
            result.append({'name':getattr(tool,'name',type(tool).__name__),
                'description':getattr(tool,'description',''), 'schema':schema})
    return result


def adapter_provider(model, declared):
    for _ in range(4):
        bound = getattr(model,'bound',None)
        if bound is None or bound is model:
            break
        model = bound
    module = type(model).__module__
    for package,provider in (('langchain_anthropic','anthropic'),('langchain_google_genai','google_genai'),
            ('langchain_cerebras','cerebras'),('langchain_groq','groq'),('langchain_deepseek','deepseek'),
            ('langchain_xai','xai'),('langchain_ollama','ollama'),('langchain_community.chat_models.ollama','ollama')):
        if module.startswith(package):
            return provider
    return declared


@lru_cache(maxsize=64)
def _adapter_version(package):
    try:
        return version(package)
    except PackageNotFoundError:
        return 'unknown'


def profile(request, budget):
    model = request.model
    bound_settings = {}
    # Binding wrappers may expose their actual concrete model; router wrappers
    # that decide later must not contaminate another model's feedback.
    for _ in range(4):
        bound = getattr(model, 'bound', None)
        if bound is None or bound is model:
            break
        if isinstance(getattr(model,'kwargs',None),Mapping):
            bound_settings = {**model.kwargs,**bound_settings}
        model = bound
    settings = {**(getattr(model,'model_kwargs',None) or {}),**bound_settings,**dict(request.model_settings or {})}
    extra_body = getattr(model,'extra_body',None)
    if isinstance(extra_body,Mapping):
        settings = {**settings,**extra_body}
    for key in ('previous_response_id','context_management','truncation','cached_content','conversation'):
        if key not in settings and getattr(model,key,None) is not None:
            settings[key] = getattr(model,key)
    mode = 'plain'
    provider = adapter_provider(model,budget.provider)
    if provider not in PROVIDERS or budget.api_model_name == 'unknown-model' or type(model).__name__ == 'RouterAwareLLM':
        mode = 'unresolved_model'
    elif (settings.get('previous_response_id') or getattr(model,'use_previous_response_id',False)
            or settings.get('conversation') or getattr(model,'conversation',None)
            or settings.get('cached_content') or getattr(model,'cached_content',None)):
        mode = 'server_history'
    elif settings.get('context_management') or settings.get('truncation') == 'auto':
        mode = 'server_transformed'
    for message in [*request.messages,*([request.system_message] if request.system_message is not None else [])]:
        if isinstance(message.content,list):
            for block in message.content:
                if not isinstance(block, Mapping):
                    continue
                if block.get('type') in ('compaction','reasoning','thinking','redacted_thinking'):
                    mode = 'opaque_context'
                elif block.get('type') not in ('text','input_text','output_text'):
                    mode = 'multimodal'
        if getattr(message,'additional_kwargs',{}).get('function_call'):
            mode = 'legacy_function_call'
    package = type(model).__module__.split('.')[0].replace('_','-')
    adapter_version = _adapter_version(package)
    endpoints = {key:str(getattr(model,key)) for key in ('openai_api_base','base_url','anthropic_api_url',
        'api_endpoint','google_api_endpoint','project','location','vertexai','azure_endpoint','deployment_name','openai_api_version')
        if getattr(model,key,None) is not None}
    material = {'provider':provider, 'registry_key':budget.model_registry_key,
        'api_model':budget.api_model_name, 'responses':budget.use_responses_api,
        'adapter':type(model).__module__ + '.' + type(model).__qualname__,
        'adapter_version':adapter_version, 'endpoints':endpoints, 'mode':mode,
        'streaming':getattr(model,'streaming',None),
        'options':{key:getattr(model,key,None) for key in ('reasoning_effort','reasoning','thinking_level','thinking_budget','output_version')},
        'settings':settings, 'tools':_tools(request.tools)}
    # Only a digest is persisted; endpoints, prompts and tool schemas are never stored.
    return _hash(json.dumps(material,sort_keys=True,default=str,separators=(',',':'))), mode


def response_model_matches(response, api_name, provider=''):
    message = _final_message(response)
    if message is None:
        return True
    metadata = message.response_metadata or {}
    actual = metadata.get('model_name') or metadata.get('model') or metadata.get('model_version')
    if not isinstance(actual,str) or not actual:
        return True  # Some adapters report usage without a model identifier.
    expected, actual = api_name.removeprefix('models/'), actual.removeprefix('models/')
    if provider == 'ollama' and ':' not in expected and actual == expected + ':latest':
        return True
    return actual == expected or bool(re.fullmatch(re.escape(expected) + r'-(?:\d{8}|\d{4}-\d{2}-\d{2}|\d{3})',actual))


class UsageFeedback:
    """Bounded samples, isolated by conversation branch and request profile."""
    def __init__(self, archive=None):
        self.archive = archive
        self._memory = OrderedDict()
        self._lock = threading.RLock()

    @contextmanager
    def _database(self):
        # Feedback must not wait for a busy archive writer or delay streaming.
        # WAL/schema are already initialized by the archive; no DDL or retries.
        with closing(sqlite3.connect(str(self.archive.path),timeout=.05,isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            yield db

    def _samples(self, scope, fingerprint):
        if self.archive is None:
            return [row for row in self._memory.get((scope,fingerprint), []) if row['status']=='matched'][-MAX_SAMPLES:]
        with self._database() as db:
            return [dict(row) for row in db.execute(
                "SELECT base_input,reported_input,status FROM context_usage_samples WHERE scope_hash=? AND profile_hash=? AND status='matched' ORDER BY recorded_at DESC,rowid DESC LIMIT ?",
                (scope,fingerprint,MAX_SAMPLES))]

    def correction(self, scope_key, fingerprint, mode, base_input):
        if mode != 'plain':
            return 0,0,'incomparable_context'
        if self.archive is None:
            with self._lock:
                rows = self._samples(_hash(scope_key),fingerprint)
        else:
            rows = self._samples(_hash(scope_key),fingerprint)
        comparable = [row for row in rows if row['status'] == 'matched']
        if len(comparable) < MIN_SAMPLES:
            return 0,len(comparable),'warming_up'
        # Require repeated evidence. A single noisy sample cannot set the
        # adjustment: use the median of the latest bounded comparable window.
        errors = sorted(max(0,row['reported_input']/row['base_input']-1) for row in comparable)
        factor = min(MAX_UPLIFT,errors[len(errors)//2])
        return math.ceil(base_input*factor),len(comparable),'calibrated'

    def record(self, *, sample_id, scope_key, fingerprint, base_input, calibrated_input,
               reported_input, status, source):
        scope = _hash(scope_key)
        if status == 'matched':
            if base_input < 1024:
                status = 'insufficient_size'
            elif not .5 <= reported_input/base_input <= 1 + MAX_UPLIFT:
                status = 'outside_calibration_bounds'
        sample = {'base_input':base_input, 'reported_input':reported_input,'status':status}
        if self.archive is None:
            with self._lock:
                key = (scope,fingerprint)
                entries = self._memory.setdefault(key,[])
                if any(row.get('sample_id') == sample_id for row in entries):
                    return status
                entries.append({**sample,'sample_id':sample_id})
                keep = {row['sample_id'] for row in entries[-MAX_SAMPLES:]}
                keep.update(row['sample_id'] for row in [row for row in entries if row['status']=='matched'][-MAX_SAMPLES:])
                entries[:] = [row for row in entries if row['sample_id'] in keep]
                self._memory.move_to_end(key)
                while len(self._memory) > MAX_PROFILES:
                    self._memory.popitem(last=False)
                return status
        timestamp = datetime.now(timezone.utc).isoformat()
        with self._database() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO context_usage_samples VALUES(?,?,?,?,?,?,?,?,?,?)',(
                sample_id,scope,_hash(scope_key.rsplit(':branch:',1)[0]),fingerprint,
                base_input,calibrated_input,reported_input,status,source,timestamp))
            db.execute("DELETE FROM context_usage_samples WHERE scope_hash=? AND profile_hash=? AND rowid NOT IN (SELECT rowid FROM context_usage_samples WHERE scope_hash=? AND profile_hash=? ORDER BY recorded_at DESC,rowid DESC LIMIT ?) AND rowid NOT IN (SELECT rowid FROM context_usage_samples WHERE scope_hash=? AND profile_hash=? AND status='matched' ORDER BY recorded_at DESC,rowid DESC LIMIT ?)",
                (scope,fingerprint,scope,fingerprint,MAX_SAMPLES,scope,fingerprint,MAX_SAMPLES))
            db.execute('DELETE FROM context_usage_samples WHERE scope_hash=? AND profile_hash NOT IN (SELECT profile_hash FROM context_usage_samples WHERE scope_hash=? GROUP BY profile_hash ORDER BY max(rowid) DESC LIMIT ?)',
                (scope,scope,64))
            db.execute('COMMIT')
        return status

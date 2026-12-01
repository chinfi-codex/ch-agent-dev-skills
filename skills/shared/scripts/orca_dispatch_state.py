"""Durable Orca observations. Worker completion never grants project delivery."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from state_store import FileLock, StateError, atomic_json_write, atomic_write

SCHEMA = 'agent-dev.orca-dispatch/v1'
STATES = {'active', 'unknown', 'settled', 'failed', 'stopped'}


def _bytes(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False) + '\n').encode()


def _hash(value):
    return hashlib.sha256(_bytes(value)).hexdigest()


def _text(value):
    return isinstance(value, str) and bool(value.strip())


class StateStore:
    """All reads verify immutable receipt hashes; all mutations hold a POSIX lock.

    root is the campaign artifact root. binding fixes campaign/issue/context_hash,
    role and routes. record accepts observations, not arbitrary state documents.
    exited=True requires a receipt observation {exited: true}; callers must source
    observations from the CLI adapter, never from a worker's self-report.
    """
    def __init__(self, path, root):
        self.root = Path(root).resolve(strict=True)
        self.path = Path(path).resolve()
        self._inside(self.path)
        self.lock = self.path.with_name(self.path.name + '.lock')
        self.raw = self.path.with_name(self.path.stem + '-receipts')

    def _inside(self, path):
        resolved = Path(path).resolve()
        if not resolved.is_relative_to(self.root) or resolved == self.root:
            raise StateError('state artifact escapes campaign root')
        return resolved

    def _load(self):
        self._inside(self.path)
        doc = json.loads(self.path.read_text())
        if (not isinstance(doc, dict) or doc.get('schema') != SCHEMA
                or not isinstance(doc.get('attempts'), dict)
                or not isinstance(doc.get('messages'), dict)
                or not isinstance(doc.get('binding'), dict)
                or doc.get('binding_hash') != _hash(doc['binding'])):
            raise StateError('invalid Orca state schema/binding')
        self._binding(doc['binding'])
        active = doc.get('active')
        if active is not None and active not in doc['attempts']:
            raise StateError('active attempt missing')
        live = 0
        for ident, attempt in doc['attempts'].items():
            if (attempt.get('dispatch') != ident or attempt.get('state') not in STATES
                    or type(attempt.get('exited')) is not bool):
                raise StateError('invalid persisted attempt')
            live += not attempt['exited']
            for ref in attempt.get('receipts', []):
                receipt = self._inside(self.root / ref['path'])
                if hashlib.sha256(receipt.read_bytes()).hexdigest() != ref['sha256']:
                    raise StateError('receipt hash mismatch')
        if live > 1:
            raise StateError('multiple live attempts')
        return doc

    @staticmethod
    def _binding(binding):
        if (not isinstance(binding, dict)
                or set(binding) != {'campaign', 'issue', 'context_hash', 'role', 'routes'}
                or not all(_text(binding[k]) for k in ('campaign', 'issue', 'role'))
                or not isinstance(binding['context_hash'], str)
                or not re.fullmatch('[0-9a-f]{64}', binding['context_hash'])
                or not isinstance(binding['routes'], list) or not binding['routes']):
            raise StateError('invalid dispatch binding')
        _bytes(binding)

    def init(self, binding):
        self._binding(binding)
        self._inside(self.lock)
        with FileLock(self.lock):
            if self.path.exists():
                doc = self._load()
                if doc['binding'] != binding:
                    raise StateError('cross issue/context/role/routes reuse')
                return doc
            doc = dict(schema=SCHEMA, binding=copy.deepcopy(binding), binding_hash=_hash(binding),
                       attempts={}, messages={}, active=None)
            atomic_json_write(self.path, doc)
            return doc

    def read(self, binding=None):
        self._inside(self.lock)
        with FileLock(self.lock):
            doc = self._load()
            if binding is not None and doc['binding'] != binding:
                raise StateError('binding differs')
            return doc

    def _receipt(self, receipt):
        if not isinstance(receipt, dict):
            raise StateError('raw observation receipt required')
        data = _bytes(receipt)
        sha = hashlib.sha256(data).hexdigest()
        path = self.raw / (sha + '.json')
        self._inside(path)
        if path.exists() and path.read_bytes() != data:
            raise StateError('immutable receipt conflict')
        if not path.exists():
            atomic_write(path, data)
        return {'path': str(path.relative_to(self.root)), 'sha256': sha}

    def record(self, attempt):
        required = {'runtime', 'run', 'task', 'dispatch', 'route_id', 'state', 'exited', 'receipt'}
        if (not isinstance(attempt, dict) or set(attempt) != required
                or not all(_text(attempt[k]) for k in ('runtime','run','task','dispatch','route_id'))
                or attempt['state'] not in STATES or type(attempt['exited']) is not bool
                or not isinstance(attempt['receipt'], dict)):
            raise StateError('invalid attempt observation')
        if attempt['exited'] and attempt['receipt'].get('observation', {}).get('exited') is not True:
            raise StateError('confirmed exit observation required')
        if attempt['exited'] and attempt['state'] in {'active', 'unknown'}:
            raise StateError('live state cannot be confirmed exited')
        self._inside(self.lock)
        with FileLock(self.lock):
            doc = self._load()
            ident = attempt['dispatch']
            old = doc['attempts'].get(ident)
            current = doc['attempts'].get(doc['active'])
            if current and doc['active'] != ident and not current['exited']:
                raise StateError('previous attempt exit unconfirmed')
            if old and doc['active'] != ident:
                raise StateError('cannot reactivate stale dispatch')
            keys = ('runtime', 'run', 'task', 'route_id')
            if old and any(old[k] != attempt[k] for k in keys):
                raise StateError('dispatch identity changed')
            if current and any(current[k] != attempt[k] for k in ('runtime','run','task')):
                raise StateError('cross runtime/run/task reuse')
            if old and old['exited'] and not attempt['exited']:
                raise StateError('exited attempt cannot restart')
            ref = self._receipt(attempt['receipt'])
            value = {k: copy.deepcopy(v) for k, v in attempt.items() if k != 'receipt'}
            value['receipts'] = copy.deepcopy(old['receipts']) if old else []
            if ref not in value['receipts']:
                value['receipts'].append(ref)
            if old and 'outcome' in old:
                value['outcome'] = old['outcome']
            doc['attempts'][ident] = value
            doc['active'] = ident
            atomic_json_write(self.path, doc)
            return doc

    def apply_message(self, message):
        required = ('runtime','run','task','dispatch','id','type')
        if not isinstance(message, dict) or not all(_text(message.get(k)) for k in required):
            raise StateError('message identity required')
        if message['type'] == 'worker_done' and message.get('outcome') not in {'succeeded','failed'}:
            raise StateError('worker_done outcome required')
        self._inside(self.lock)
        with FileLock(self.lock):
            doc = self._load()
            attempt = doc['attempts'].get(message['dispatch'])
            if not attempt or any(attempt[k] != message[k] for k in ('runtime','run','task')):
                raise StateError('foreign message')
            key = json.dumps([message[k] for k in required[:5]])
            digest = _hash(message)
            if key in doc['messages']:
                if doc['messages'][key]['sha256'] != digest:
                    raise StateError('message ID conflict')
                return doc
            ref = self._receipt(message)
            doc['messages'][key] = dict(sha256=digest, receipt=ref)
            attempt['receipts'].append(ref)
            if doc['active'] == message['dispatch']:
                if message['type'] == 'worker_done':
                    attempt['outcome'] = message['outcome']
                elif message['type'] in {'timeout', 'unknown'}:
                    attempt['state'] = 'unknown'
            atomic_json_write(self.path, doc)
            return doc


class DispatchLocation:
    """A ticket-wide claim, independent of state path, role and context version."""
    def __init__(self, root, issue):
        if not re.fullmatch(r'issue-[0-9]+[a-z]?', issue):
            raise StateError('invalid issue ownership key')
        self.root = Path(root).resolve(strict=True)
        self.directory = self.root / 'impl' / issue
        self.path = self.directory / 'orca-dispatch-location.json'
        self.lock = self.directory / 'orca-dispatch-location.lock'
        for path in (self.path, self.lock):
            if not path.resolve().is_relative_to(self.root):
                raise StateError('ownership path escapes campaign')

    def claim(self, store, operation, binding):
        expected = dict(schema='agent-dev.orca-location/v1', binding=binding,
                        state=str(store.path), operation=str(operation))
        for path in (self.path, store.path, operation):
            store._inside(path)
            if path.is_symlink():
                raise StateError('symlink dispatch artifact refused')
        if self.path.exists():
            registered = json.loads(self.path.read_text())
            started = registered.pop('started', False)
            if registered != expected:
                raise StateError('ticket dispatch ownership differs')
            if started and (not store.path.is_file() or not operation.is_file()):
                raise StateError('registered dispatch artifact missing')
            return
        # Old dispatches predate registration. Do not silently start from an
        # empty replacement file when another location already has an attempt.
        for path in self.root.rglob('*.json'):
            if path == self.path:
                continue
            try:
                value = json.loads(path.read_text())
            except (ValueError, OSError):
                raise StateError('unreadable legacy artifact requires reconciliation')
            if not isinstance(value, dict):
                continue
            previous = value.get('binding', {})
            if (isinstance(previous, dict) and previous.get('issue') == binding['issue']
                    and (value.get('schema') == SCHEMA or value.get('action') == 'start')):
                raise StateError('legacy dispatch location requires reconciliation')
        atomic_json_write(self.path, expected)

    def mark_started(self):
        value = json.loads(self.path.read_text())
        value['started'] = True
        atomic_json_write(self.path, value)

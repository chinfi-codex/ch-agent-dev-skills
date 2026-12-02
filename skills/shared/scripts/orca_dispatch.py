#!/usr/bin/env python3
"""Conservative local Orca dispatch. Unknown effects never authorize another launch."""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import dispatch_config
import ticket_context
from orca_cli import OrcaCLI
from orca_dispatch_state import StateStore, DispatchLocation
from orca_workspace import validate_workspace
from state_store import FileLock, atomic_json_write

FAILURES = {'model-unavailable', 'rate-limited', 'provider-unavailable'}


class Dispatcher:
    def __init__(self, config, context, state, worktree, primary, cli, catalog=None,
                 role='development'):
        self.context_path = Path(context).resolve()
        self.context = ticket_context.load_context(self.context_path)
        self.worktree, self.primary = Path(worktree).resolve(), Path(primary).resolve()
        self.cli, self.role = cli, role
        self.catalog_checked = catalog is not None
        self.routes = dispatch_config.resolve(
            dispatch_config.validate(config, catalog, host='orca'), 'orca', role)['routes']
        self.root = self.context_path.parent.parent.parent
        self.store = StateStore(state, self.root)
        self.binding = dict(campaign=self.context['feature_dir'], issue=self.context['issue_id'],
                            context_hash=self.context['gate2_context_digest'], role=role,
                            routes=self.routes)
        self.op = Path(state).resolve().with_suffix('.operation.json')
        self.store._inside(self.op)
        self.location = DispatchLocation(self.root, self.context['issue_id'])
        self.lock = self.location.lock

    def plan(self):
        return dict(ok=True, state='planned', routes=self.routes, binding=self.binding)

    def _operation(self):
        self.location.claim(self.store, self.op, self.binding)
        value = json.loads(self.op.read_text()) if self.op.exists() else {}
        if value and value.get('binding') != self.binding:
            raise ValueError('operation binding differs')
        return value

    def _call(self, args, data):
        # The intent survives timeout, crash, or unparseable output. It is not a
        # fabricated dispatch and cannot be retried by issuing another start.
        self.location.mark_started()
        atomic_json_write(self.op, data)
        receipt = self.cli.call(args, self.worktree)
        data['receipt'] = receipt
        atomic_json_write(self.op, data)
        return receipt

    def start(self, spec_file, run=None, task=None, retry=False):
        if not self.catalog_checked:
            return dict(ok=False, state='blocked', error='capability_catalog_required')
        with FileLock(self.lock):
            self.location.claim(self.store, self.op, self.binding)
            self.store.init(self.binding)
            previous = self._operation()
            if previous and not retry:
                return dict(ok=False, state='unknown', error='operation_already_recorded', operation=previous)
            index, old = 0, None
            if retry:
                if previous.get('retry_of') and not previous.get('dispatch'):
                    return dict(ok=False, state='unknown', error='retry_already_recorded', operation=previous)
                choice = self.next()
                if not choice['ok']:
                    return choice
                index, old = choice['index'], choice['dispatch']
                if previous.get('retry_of') == old:
                    return dict(ok=False, state='unknown', error='retry_already_recorded', operation=previous)
                doc = self.store.read(self.binding)
                active = doc['attempts'][doc['active']]
                run, task = active['run'], active['task']
            if subprocess.check_output(['git', 'status', '--porcelain'], cwd=self.worktree, text=True).strip():
                return dict(ok=False, state='blocked', error='dirty_workspace')
            workspace = validate_workspace(self.context_path, self.worktree, self.primary, self.cli)
            if not workspace['ok']:
                return workspace
            spec = Path(spec_file).resolve(strict=True)
            if not spec.is_file():
                raise ValueError('spec-file must be a file')
            data = dict(action='start', binding=self.binding,
                        spec_file=str(spec), spec_sha256=hashlib.sha256(spec.read_bytes()).hexdigest(),
                        index=index, retry_of=old)
            # Every write is recorded before invocation. A partial run/task
            # creation remains recoverable and never silently creates duplicates.
            for kind, ident in [('run', run), ('task', task)]:
                if ident:
                    data[kind] = ident
                    continue
                args = ['orchestration', kind + '-create']
                args += ['--objective', 'Orca project dispatch'] if kind == 'run' else [
                    '--run', data['run'], '--spec-file', str(spec)]
                receipt = self._call(args, data)
                payload = receipt.get('json') or {}
                if not receipt['ok']:
                    code = (payload.get('error') or {}).get('code')
                    return dict(ok=False, state='blocked' if code == 'no_active_sender_terminal' else 'unknown',
                                error='coordinator_unbound' if code == 'no_active_sender_terminal' else code,
                                receipt=receipt)
                ident = (payload.get('result', {}).get(kind) or {}).get('id')
                if not isinstance(ident, str) or not ident:
                    return dict(ok=False, state='unknown', receipt=receipt)
                data[kind] = ident
            route = self.routes[index]
            args = ['orchestration', 'worker-start', '--run', data['run'], '--task', data['task'],
                    '--worktree', workspace['selector'], '--agent', route['agent-cli'],
                    '--model', route['model'], '--effort', route['effort'], '--full']
            if old:
                args += ['--retry-of', old]
            receipt = self._call(args, data)
            return self._observe_receipt(receipt, data, route)

    def _observe_receipt(self, receipt, operation, route):
        payload = receipt.get('json')
        def reject(reason):
            operation.update(observation_authorized=False, failure=None, receipt=receipt)
            atomic_json_write(self.op, operation)
            return dict(ok=False, state='unknown', error=reason, receipt=receipt)
        if not isinstance(payload, dict):
            return reject('observation_transport_unverified')
        result = payload.get('result')
        if not isinstance(result, dict):
            return reject('worker_identity_unverified')
        if (receipt.get('ok') is not True or receipt.get('exit') != 0
                or receipt.get('state') != 'succeeded' or payload.get('ok') is not True):
            return reject('observation_transport_unverified')
        # These fields are deliberately a strict observation contract. Current
        # local environment cannot launch a worker; unrecognised schemas remain
        # unknown instead of being inferred from exit=0 or fixture examples.
        worker = result.get('worker')
        if not isinstance(worker, dict):
            return reject('worker_identity_unverified')
        dispatch = worker.get('dispatchId')
        if (worker.get('runId') != operation['run'] or worker.get('taskId') != operation['task']
                or (operation.get('dispatch') and dispatch != operation['dispatch'])):
            return reject('worker_identity_unverified')
        metadata = payload.get('_meta')
        if not isinstance(metadata, dict):
            return reject('runtime_identity_unverified')
        runtime = metadata.get('runtimeId')
        active = self.store.read(self.binding)
        current = active['attempts'].get(active['active'])
        if current and runtime != current['runtime']:
            return reject('runtime_identity_unverified')
        observation = worker.get('observation')
        if not isinstance(observation, dict):
            return reject('worker_observation_unverified')
        launch = worker.get('launch')
        effective = launch.get('effective', {}) if isinstance(launch, dict) else {}
        if not isinstance(effective, dict):
            return reject('worker_observation_unverified')
        ready = (receipt.get('ok') is True and worker.get('state') == 'ready'
                 and observation.get('agentWait', 'unqueried') is None
                 and effective.get('model') == route['model']
                 and effective.get('effort') == route['effort'])
        exited = observation.get('exited') is True
        failure = observation.get('failureCode')
        state = 'failed' if exited and failure in FAILURES else ('stopped' if exited else ('active' if ready else 'unknown'))
        if not all(isinstance(x, str) and x for x in (dispatch, runtime)):
            return reject('worker_identity_unverified')
        self.store.record(dict(runtime=runtime, run=operation['run'], task=operation['task'],
                               dispatch=dispatch, route_id=route['route-id'], state=state,
                               exited=exited, receipt=dict(raw=receipt, observation=observation)))
        operation.update(dispatch=dispatch, failure=failure, receipt=receipt, observation_authorized=True)
        atomic_json_write(self.op, operation)
        return dict(ok=ready or exited, state=state, dispatch=dispatch, receipt=receipt)

    def observe(self, message=None):
        with FileLock(self.lock):
            operation = self._operation()
            doc = self.store.read(self.binding)
            active = doc['attempts'].get(doc['active'])
            if not active:
                return dict(ok=False, state='unknown', operation=operation)
            if message is not None:
                self.store.apply_message(message)
            receipt = self.cli.call(['orchestration', 'worker-show', '--dispatch', active['dispatch'], '--full'], self.worktree)
            route = next(r for r in self.routes if r['route-id'] == active['route_id'])
            return self._observe_receipt(receipt, operation, route)

    def next(self):
        doc = self.store.read(self.binding)
        active = doc['attempts'].get(doc['active'])
        operation = self._operation()
        if not operation.get('observation_authorized') or not active or not active['exited'] or active['state'] != 'failed' or operation.get('failure') not in FAILURES:
            return dict(ok=False, state='blocked', error='exit_or_availability_unconfirmed')
        index = next(i for i, r in enumerate(self.routes) if r['route-id'] == active['route_id']) + 1
        if index >= len(self.routes) or len(doc['attempts']) >= 3:
            return dict(ok=False, state='blocked', error='fallback_exhausted')
        return dict(ok=True, state='planned', index=index, route=self.routes[index], dispatch=active['dispatch'])

    def control(self, action):
        if action not in {'stop', 'release'}:
            raise ValueError('unknown control')
        with FileLock(self.lock):
            operation = self._operation()
            doc = self.store.read(self.binding)
            active = doc['attempts'].get(doc['active'])
            if not active:
                return dict(ok=False, state='unknown')
            if action == 'release' and (not active['exited'] or not operation.get('observation_authorized')):
                return dict(ok=False, state='blocked', error='exit_unconfirmed')
            receipt = self.cli.call(['orchestration', 'worker-' + action, '--dispatch', active['dispatch']], self.worktree)
            # A stop/release acknowledgement alone is not a liveness proof.
            return dict(ok=False, state='unknown', receipt=receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'start', 'observe', 'stop', 'next', 'release'])
    for name in ('config', 'context', 'state', 'worktree', 'primary', 'orca-command'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--catalog', required=True)
    parser.add_argument('--role', choices=['development', 'review', 'supervisor'], default='development')
    parser.add_argument('--spec-file')
    parser.add_argument('--run')
    parser.add_argument('--task')
    parser.add_argument('--retry', action='store_true')
    parser.add_argument('--message-file')
    args = parser.parse_args()
    try:
        config = dispatch_config.read_first_yaml_block(Path(args.config))
        dispatcher = Dispatcher(config, args.context, args.state, args.worktree, args.primary,
                                OrcaCLI(args.orca_command), json.loads(Path(args.catalog).read_text()), args.role)
        if args.action == 'start':
            result = dispatcher.start(args.spec_file, args.run, args.task, args.retry)
        elif args.action == 'observe':
            result = dispatcher.observe(json.loads(Path(args.message_file).read_text()) if args.message_file else None)
        elif args.action in {'stop', 'release'}:
            result = dispatcher.control(args.action)
        else:
            result = getattr(dispatcher, args.action)()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        result = dict(ok=False, state='blocked', error=str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 2


if __name__ == '__main__':
    raise SystemExit(main())

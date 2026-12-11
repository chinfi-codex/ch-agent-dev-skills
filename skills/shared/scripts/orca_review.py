"""Read-only proof adapter for local Orca structured review workers.

No local proof JSON is authoritative. Every verification reads the runtime.
"""
import json
import os
import re
import subprocess


def query(*args):
    executable = os.environ.get('ORCA_CLI_COMMAND') or ('orca-dev' if os.environ.get('ORCA_DEV_REPO_ROOT') else 'orca')
    if not os.environ.get('ORCA_CLI_COMMAND') and not os.environ.get('ORCA_DEV_REPO_ROOT') and __import__('sys').platform.startswith('linux'):
        executable = 'orca-ide'
    result = subprocess.run([executable, *args, '--environment', 'local', '--json', *(['--full'] if args[0] == 'orchestration' else [])],
                            capture_output=True, text=True, timeout=30, check=True)
    data = json.loads(result.stdout)
    if data.get('ok') is not True or not isinstance(data.get('result'), dict):
        raise ValueError('Orca runtime query failed')
    return data['result']


def marker(text, prefix):
    lines = [line[len(prefix):] for line in str(text).splitlines() if line.startswith(prefix)]
    if len(lines) != 1:
        raise ValueError('missing or ambiguous Orca review marker: ' + prefix)
    value = json.loads(lines[0])
    if not isinstance(value, dict):
        raise ValueError('Orca marker must be an object')
    return value


def _read(reviewer, config):
    import dispatch_config
    import orca_routes
    dispatch_id = reviewer.get('dispatch_id', '')
    if not isinstance(dispatch_id, str) or not re.fullmatch(r'ctx_[A-Za-z0-9_-]+', dispatch_id):
        raise ValueError('Orca identity requires dispatch_id')
    snapshot = query('orchestration', 'worker-show', '--dispatch', dispatch_id)
    dispatch, worker = snapshot['dispatch'], snapshot['worker']
    session = reviewer['session']
    if dispatch.get('id') != dispatch_id or dispatch.get('hostScope') != {'kind': 'local', 'hostId': 'local'}:
        raise ValueError('Orca dispatch/host mismatch')
    if dispatch.get('processIncarnation') != 'structured:' + session:
        raise ValueError('only exact local structured session is supported')
    effects = [e for e in worker.get('effects', []) if e.get('kind') == 'terminal' and e.get('role') == 'agent']
    if len(effects) != 1 or effects[0].get('sessionId') != session or effects[0].get('id') != dispatch.get('assigneeHandle'):
        raise ValueError('Orca session/assignee mismatch')
    launch = worker['startOptions']['launch']
    resolved = dispatch_config.resolve(dispatch_config.validate(config), 'orca', reviewer['role'], reviewer.get('tier', 'default'))
    if not orca_routes.match(resolved['routes'], launch['requested'], launch['effective']):
        raise ValueError('Orca launch is outside configured routes')
    effective = launch['effective']
    if any(reviewer.get(k) != effective.get(k) for k in ('model', 'effort')):
        raise ValueError('Orca effective model/effort mismatch')
    if worker.get('dispatchId') != dispatch_id:
        raise ValueError('Orca worker dispatch mismatch')
    if reviewer['role'] != 'review':
        return {'session': session, 'model': effective['model'], 'effort': effective['effort'], 'dispatch_id': dispatch_id}
    if dispatch.get('status') != 'completed' or worker.get('state') != 'succeeded':
        raise ValueError('Orca reviewer has not succeeded')
    tasks = query('orchestration', 'task-list', '--run', dispatch['runId'])['tasks']
    matches = [t for t in tasks if t.get('id') == dispatch.get('taskId') and t.get('run_id') == dispatch['runId']]
    if len(matches) != 1:
        raise ValueError('Orca task identity mismatch')
    task = matches[0]
    spec = marker(task['spec'], 'AGENT_DEV_REVIEW_SCOPE:')
    if not spec.get('worktree') or not worker.get('worktreeId', '').endswith('::' + spec['worktree']):
        raise ValueError('Orca review worktree mismatch')
    if spec.get('role') != 'review':
        raise ValueError('Orca task was not dispatched for review')
    result = json.loads(task['result'])
    handle = dispatch['assigneeHandle']
    if (task.get('status') != 'completed' or result.get('provenance') != 'worker_report'
            or result.get('outcome') != 'succeeded' or result.get('reportedBy') != handle
            or result.get('completedBy') != handle):
        raise ValueError('Orca completion provenance mismatch')
    binding = marker(result['body'], 'AGENT_DEV_REVIEW_RESULT:')
    for key in ('head', 'tree', 'feature', 'round', 'main_head'):
        if not spec.get(key) or spec[key] != binding.get(key):
            raise ValueError('Orca frozen scope mismatch: ' + key)
    if spec.get('review_scope') or binding.get('review_scope'):
        if spec.get('review_scope') != binding.get('review_scope'):
            raise ValueError('Orca frozen scope mismatch: review_scope')
        if spec.get('incremental_base') != binding.get('incremental_base'):
            raise ValueError('Orca frozen scope mismatch: incremental_base')
    if not binding.get('report_sha256'):
        raise ValueError('Orca report hash missing')
    from host_adapters import _review_binding
    binding = _review_binding(binding)
    return {'session': session, 'role': 'supervisor-review', 'model': effective['model'],
            'effort': effective['effort'], 'review': binding, 'dispatch_id': dispatch_id,
            'run_id': dispatch['runId'], 'task_id': dispatch['taskId'],
            'agent_cli': effective['agent'], 'proof_source': 'orca-local-structured-dispatch'}


def read(reviewer, config):
    try:
        return _read(reviewer, config)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("unsupported or malformed Orca native record: " + str(exc)) from exc
    except subprocess.SubprocessError as exc:
        raise ValueError("Orca runtime CLI failed: " + str(exc)) from exc


def write_binding(reviewer, implementer, binding, config):
    # Worker must publish its own result; the coordinator cannot synthesize it here.
    from host_adapters import _session_id
    reviewer_session = _session_id(reviewer)
    implementer_session = _session_id(implementer)
    if not reviewer_session or not implementer_session or reviewer_session == implementer_session:
        raise ValueError('reviewer and implementer must be different sessions')
    record = read(reviewer, config)
    if record.get('role') != 'supervisor-review' or record['review'] != binding:
        raise ValueError('Orca worker result does not bind this exact review')
    return {'ok': True, 'written': True, 'requires_native_apply': False, 'host': 'orca',
            'session': reviewer_session, 'review': binding, 'native_session': record,
            'channel': 'orca-worker-result-readback'}


def main():
    import argparse
    import hashlib
    from pathlib import Path
    import review_receipt
    parser = argparse.ArgumentParser(description='Build Orca scope/result markers; never writes a trusted receipt')
    parser.add_argument('action', choices=('scope', 'result'))
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--round', type=int, default=1)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--worktree', type=Path)
    parser.add_argument('--review-scope', choices=('full', 'incremental'), default='full')
    parser.add_argument('--incremental-base')
    args = parser.parse_args()
    candidate = json.loads(args.candidate.read_text())
    incremental_base = args.incremental_base
    if args.review_scope == 'incremental' and not incremental_base:
        handoff_path = args.candidate.parent / 'review-handoff.json'
        if handoff_path.is_file():
            handoff = json.loads(handoff_path.read_text())
            rec = handoff.get('review_scope_recommendation') or {}
            incremental_base = rec.get('incremental_base') or (handoff.get('previous') or {}).get('candidate')
        if not incremental_base:
            parser.error('incremental review-scope requires --incremental-base or sibling review-handoff.json')
    value = {'feature': candidate['feature'], 'head': candidate['candidate'],
             'tree': candidate['candidate_tree'], 'base': candidate.get('review_base', candidate['main_head']),
             'round': args.round}
    if args.review_scope == 'incremental':
        value['review_scope'] = 'incremental'
        value['incremental_base'] = incremental_base
    if args.action == 'scope':
        if args.worktree is None:
            parser.error('scope requires --worktree')
        marker_value = {'role': 'review', 'feature': value['feature'], 'head': value['head'],
                        'tree': value['tree'], 'main_head': value['base'], 'round': value['round'],
                        'worktree': str(args.worktree.resolve())}
        if args.review_scope == 'incremental':
            marker_value['review_scope'] = 'incremental'
            marker_value['incremental_base'] = incremental_base
        prefix = 'AGENT_DEV_REVIEW_SCOPE:'
    else:
        if args.report is None:
            parser.error('result requires --report')
        value['report_sha256'] = hashlib.sha256(args.report.read_bytes()).hexdigest()
        marker_value = review_receipt._feature_review_action(value)
        prefix = 'AGENT_DEV_REVIEW_RESULT:'
    print(prefix + json.dumps(marker_value, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()


def resource_blockers(worktrees):
    from pathlib import Path
    targets = {str(Path(p).resolve()) for p in worktrees}
    if not targets:
        return []
    try:
        agents = query('agent', 'list')['agents']
        blockers = []
        for agent in agents:
            workspace = str(agent.get('worktreeId', '')).partition('::')[2]
            if workspace and str(Path(workspace).resolve()) in targets:
                # Done means turn completion, not process exit; keep until released.
                blockers.append('Orca session still owns worktree: ' + str(agent.get('orcaSessionId')))
        return blockers
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        return ['Orca resource state unknown: ' + str(exc)]

"""Conservative Orca identity observation; native session schema is unverified.

Local artifacts locate resources only. Neither those artifacts nor worker text
can establish native identity, liveness, model, or candidate bindings.
"""
import json
from pathlib import Path


def observe(cli, cwd, dispatch, timeout=60):
    if not isinstance(dispatch, str) or not dispatch.strip():
        raise ValueError('dispatch ID required')
    receipt = cli.call(['orchestration', 'worker-show', '--dispatch', dispatch, '--full'], cwd, timeout)
    # Actual worker/underlying agent session fields have not been established
    # in this environment. Do not guess agent-show selectors from worker text.
    return {'host': 'orca', 'dispatch': dispatch, 'verified': False,
            'session_activity': 'unknown', 'state': 'unsupported',
            'reason': 'native_session_schema_unverified', 'receipts': [receipt]}


def resource_state(repo, subject):
    root = Path(repo).resolve()
    feature = subject.get('feature_dir')
    candidate = Path(feature) if feature else Path('dev/features') / str(subject.get('feature', ''))
    directory = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not directory.is_relative_to(root / 'dev/features'):
        return {'sessions': [], 'blockers': ['Orca resource scope escapes repository']}
    ident = str(subject.get('id', '')) if subject.get('kind') == 'issue' else None
    if ident is not None and (not ident.startswith('issue-') or '/' in ident or '..' in ident):
        return {'sessions': [], 'blockers': ['Invalid Orca issue scope']}
    sessions, blockers = [], []

    def block(path, reason='Orca session activity unknown'):
        sessions.append({'host':'orca', 'session':None, 'artifact':str(path),
                         'session_activity':'unknown',
                         'capabilities':{'session_activity':'unknown', 'worktree_reachable':'unknown'}})
        blockers.append(reason + ': ' + str(path))

    def read(path):
        if path.is_symlink() or not path.resolve().is_relative_to(directory):
            raise ValueError('noncanonical or escaped artifact')
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError('artifact is not an object')
        return value

    # Legacy --state allowed any campaign location, including another issue's
    # directory. Physical placement is never evidence of ticket ownership.
    for path in sorted(directory.rglob('*.json')) if directory.exists() else []:
        try:
            document = read(path)
        except (ValueError, OSError):
            block(path, 'Unreadable artifact has unknown Orca ownership')
            continue
        schema = document.get('schema')
        registry = schema == 'agent-dev.orca-location/v1' or path.name == 'orca-dispatch-location.json'
        located = registry or schema == 'agent-dev.orca-dispatch/v1' or document.get('action') == 'start'
        if not located and path.name not in ('orca-state.json', 'orca-state.operation.json'):
            continue
        binding = document.get('binding')
        owner = binding.get('issue') if isinstance(binding, dict) else None
        if ident and owner and owner != ident:
            continue
        block(path)
        if not registry:
            continue
        if schema != 'agent-dev.orca-location/v1' or not owner:
            block(path, 'Invalid dispatch registry')
            continue
        for key in ('state', 'operation'):
            try:
                target = Path(document[key])
                if (not target.is_absolute() or str(target.resolve()) != str(target)
                        or target.is_symlink() or not target.is_relative_to(directory)):
                    raise ValueError('noncanonical registry target')
                observed = read(target)
                if observed.get('binding') != binding:
                    raise ValueError('registry target binding differs')
                expected = observed.get('schema') == 'agent-dev.orca-dispatch/v1' if key == 'state' else observed.get('action') == 'start'
                if not expected:
                    raise ValueError('invalid registry target schema')
            except (ValueError, OSError, KeyError, TypeError):
                block(path, 'Registered dispatch target missing or invalid')
    return {'sessions': sessions, 'blockers': blockers}


def read_native_session(*_args, **_kwargs):
    raise ValueError('Orca native review binding unsupported: verified session schema unavailable')

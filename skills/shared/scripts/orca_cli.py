#!/usr/bin/env python3
"""Bounded local Orca argv transport. Receipts are observations, never retries."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess


def _text(value):
    return value.decode('utf-8', errors='replace') if isinstance(value, bytes) else value or ''


def _receipt(stdout):
    try:
        value = json.loads(stdout)
        return value if isinstance(value, dict) else None
    except (ValueError, TypeError):
        return None


class OrcaCLI:
    def __init__(self, command):
        path = Path(command)
        if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError('Orca command must be an existing absolute executable')
        self.command = str(path)

    def call(self, args, cwd, timeout=60):
        """Return raw outputs plus parsed object; protocol ambiguity stays unknown.

        Text --help is intentionally not protocol success. Explicit CLI failures
        remain failed with their recovery/request/next fields in ``json``.
        """
        if not isinstance(args, (list, tuple)) or not args or any(
                not isinstance(x, str) or '\0' in x for x in args):
            raise ValueError('args must be a nonempty string argv sequence')
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout must be finite and positive')
        args = list(args)
        if any(x == '--on' or x.startswith('--on=') for x in args):
            raise ValueError('remote placement is outside the local transport contract')
        for i, arg in enumerate(args):
            if arg == '--environment' and (i + 1 == len(args) or args[i + 1] != 'local'):
                raise ValueError('only local environment is supported')
            if arg.startswith('--environment=') and arg != '--environment=local':
                raise ValueError('only local environment is supported')
        if not any(x == '--environment' or x.startswith('--environment=') for x in args):
            args += ['--environment', 'local']
        if '--help' not in args and '--json' not in args:
            args += ['--json']
        argv = [self.command] + args
        directory = Path(cwd).resolve(strict=True)
        if not directory.is_dir():
            raise ValueError('cwd must be an existing directory')
        result = {'ok': False, 'state': 'unknown', 'exit': None,
                  'stdout': '', 'stderr': '', 'json': None, 'argv': argv}
        try:
            process = subprocess.run(argv, cwd=str(directory), shell=False,
                                     capture_output=True, text=True, timeout=timeout)
            result.update(exit=process.returncode, stdout=process.stdout, stderr=process.stderr)
        except subprocess.TimeoutExpired as exc:
            result.update(stdout=_text(exc.stdout), stderr=_text(exc.stderr), error='timeout')
        except OSError as exc:
            result.update(error='execution_error', stderr=str(exc))
        result['json'] = _receipt(result['stdout'])
        if result['exit'] is not None and result['json'] is not None:
            result['ok'] = result['exit'] == 0 and result['json'].get('ok') is True
            result['state'] = 'succeeded' if result['ok'] else 'failed'
        return result

    def probe(self, cwd, timeout=60):
        evidence = {name: self.call(args, cwd, timeout) for name, args in (
            ('status', ['status']), ('agents', ['agent', 'installed']),
            ('worker_help', ['orchestration', 'worker-start', '--help']))}
        help_result = evidence['worker_help']
        ok = (evidence['status']['ok'] and evidence['agents']['ok']
              and help_result['exit'] == 0 and bool(help_result['stdout'].strip()))
        return {'ok': bool(ok), 'state': 'observed' if ok else 'unknown',
                'evidence': evidence}


def call(args, cwd, timeout=60, *, command=None):
    return OrcaCLI(command or os.environ.get('ORCA_CLI_COMMAND', '')).call(args, cwd, timeout)


def probe(cwd, timeout=60, *, command=None):
    return OrcaCLI(command or os.environ.get('ORCA_CLI_COMMAND', '')).probe(cwd, timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['probe'])
    parser.add_argument('--orca-command', required=True)
    parser.add_argument('--cwd', required=True)
    parser.add_argument('--timeout', type=float, default=60)
    args = parser.parse_args()
    try:
        result = probe(args.cwd, args.timeout, command=args.orca_command)
    except (ValueError, OSError) as exc:
        result = {'ok': False, 'state': 'blocked', 'error': str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 2


if __name__ == '__main__':
    raise SystemExit(main())

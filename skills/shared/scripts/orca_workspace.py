"""Read-only validation of delivery-owned workspaces against live Orca receipts."""
from pathlib import Path
import subprocess

import ticket_context


def _git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True,
                                   stderr=subprocess.PIPE, timeout=15).strip()


def validate_workspace(context_path, worktree, primary_repo, cli, timeout=60):
    """Return a verified existing selector or a conservative blocking observation.

    ``cli`` is an OrcaCLI-compatible transport. No registration, checkout,
    cleanup or issue state mutation occurs here. The context is reloaded on
    every call; callers must preserve the returned raw transport receipt.
    """
    result = {'ok': False, 'state': 'context_mismatch'}
    try:
        context = ticket_context.load_context(context_path)
        root = Path(worktree).resolve(strict=True)
        primary = Path(primary_repo).resolve(strict=True)
        if Path(_git(root, 'rev-parse', '--show-toplevel')).resolve() != root:
            raise ValueError('worktree must be the exact Git root')
        dev = root / 'dev'
        if not dev.is_symlink() or dev.resolve(strict=True) != (primary / 'dev').resolve(strict=True):
            raise ValueError('dev must link to primary dev')
        head = _git(root, 'rev-parse', 'HEAD')
        branch = _git(root, 'symbolic-ref', 'HEAD')
        if not branch.startswith('refs/heads/'):
            raise ValueError('source must be a local branch')
        source_branch = context.get('source_branch')
        if source_branch and branch != (source_branch if source_branch.startswith('refs/heads/') else 'refs/heads/' + source_branch):
            raise ValueError('source branch differs from context')
        if head != context['source_head'] or _git(root, 'rev-parse', 'HEAD^{tree}') != context['source_tree']:
            raise ValueError('source commit/tree differs from context')
        target = 'refs/heads/' + context['target_branch']
        if _git(root, 'rev-parse', target) != context['target_commit']:
            raise ValueError('target advanced; refresh delivery context')
        if _git(root, 'merge-base', target, head) != context['base']:
            raise ValueError('merge base differs from context')
        # A frozen context alone has no worktree path; the exact source branch
        # is also bound to delivery's deterministic issue branch when available.
        if context.get('issue_id') and context.get('feature_dir'):
            import artifact_scope
            scope = artifact_scope.branch_key(primary / context['feature_dir'])
            if branch != 'refs/heads/feat/' + scope + '-' + context['issue_id']:
                raise ValueError('source is not the delivery issue branch')
    except (ValueError, OSError, subprocess.SubprocessError, KeyError) as exc:
        return {**result, 'error': str(exc)}
    receipt = cli.call(['worktree', 'show', '--worktree', 'path:' + str(root)], root, timeout)
    result.update(state='unverified', receipt=receipt)
    payload = receipt.get('json') or {}
    if not receipt.get('ok'):
        error = payload.get('error')
        if isinstance(error, dict) and error.get('code') == 'selector_not_found':
            result.update(state='workspace_unregistered',
                          recovery='Coordinator must register this repository in Orca, then revalidate.')
        return result
    try:
        observed = payload['result']['worktree']
        if any(observed.get(key) != value for key, value in (
                ('path', str(root)), ('head', head), ('branch', branch), ('hostId', 'local'))):
            raise ValueError('Orca workspace differs from Git observation')
        key = observed['identity']['key']
        if not isinstance(key, str) or not key.startswith('wt2:local:') or not key[len('wt2:local:'):]:
            raise ValueError('missing local workspace identity')
        if not isinstance(observed.get('repoId'), str) or not observed['repoId']:
            raise ValueError('missing repository identity')
        selector = 'identity:' + key
        if observed['address'].get('environment') != 'local' or observed['address'].get('worktree') != selector:
            raise ValueError('workspace address mismatch')
        if observed.get('git') is not None:
            if not isinstance(observed['git'], dict) or any(
                    name in observed['git'] and observed['git'][name] != observed[name]
                    for name in ('path', 'head', 'branch')):
                raise ValueError('contradictory repeated Git observation')
        return {**result, 'ok': True, 'state': 'verified', 'selector': selector,
                'worktree': observed}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {**result, 'error': str(exc)}

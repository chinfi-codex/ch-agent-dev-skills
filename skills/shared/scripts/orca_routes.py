"""Orca role configuration only; execution belongs to the native Orca runtime."""
import copy

ROLES = ('supervisor', 'supervisor-review', 'development', 'development-escalated')


def validate(value):
    if not isinstance(value, dict) or set(value) != {'roles'}:
        raise ValueError('orca requires roles only')
    roles = value['roles']
    if not isinstance(roles, dict) or set(roles) != set(ROLES):
        raise ValueError('orca requires all four roles')
    for name, policy in roles.items():
        if not isinstance(policy, dict) or set(policy) != {'primary', 'fallback'}:
            raise ValueError('orca role requires primary/fallback')
        if not isinstance(policy['fallback'], list):
            raise ValueError('orca fallback must be an ordered list')
        seen = set()
        for route in [policy['primary'], *policy['fallback']]:
            if not isinstance(route, dict) or set(route) != {'agent-cli', 'model', 'effort', 'effective-model', 'effective-effort'}:
                raise ValueError('orca route requires agent-cli/model/effort/effective-model/effective-effort')
            if route['agent-cli'] not in ('antigravity', 'codex', 'grok', 'dsh'):
                raise ValueError('unsupported Orca agent CLI')
            if any(not isinstance(v, str) or not v or v.strip() != v or any(c.isspace() for c in v) for v in route.values()):
                raise ValueError('orca route values must be explicit nonempty strings')
            if any(route[k] not in ('low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'off') for k in ('effort', 'effective-effort')):
                raise ValueError('invalid Orca effort')
            key = tuple(sorted(route.items()))
            if key in seen:
                raise ValueError('duplicate Orca route')
            seen.add(key)
    return copy.deepcopy(value)


def resolve(host, role, tier='default'):
    key = {'review': 'supervisor-review', 'supervisor': 'supervisor',
           'development': 'development-escalated' if tier == 'escalated' else 'development'}[role]
    policy = host['roles'][key]
    route = policy['primary']
    return {'host': 'orca', 'role': role, 'config-role': key,
            'context': 'current-session' if role == 'supervisor' else 'independent-subagent',
            'model': route['effective-model'], 'effort': route['effective-effort'],
            'native': {}, 'routes': [route, *policy['fallback']]}


def match(routes, requested, effective):
    return any(requested == {'agent': r['agent-cli'], 'model': r['model'], 'effort': r['effort']}
               and effective == {'agent': r['agent-cli'], 'model': r['effective-model'], 'effort': r['effective-effort']}
               for r in routes)

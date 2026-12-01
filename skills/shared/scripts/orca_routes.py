"""Pure Orca route validation; structural validity does not imply availability."""
from __future__ import annotations

ROLES = {'supervisor', 'supervisor-review', 'development', 'development-escalated'}
ROUTE_FIELDS = {'agent-cli', 'provider', 'model', 'effort'}


def validate_host(value, catalog, *, efforts, abstract_models, error):
    def fail(message):
        raise error('Orca: ' + message)

    def mapping(item, fields, name):
        if not isinstance(item, dict) or set(item) != fields:
            fail(f'{name} 必须恰含 {sorted(fields)}')

    def text(item, name):
        if not isinstance(item, str) or not item or item != item.strip() or any(c.isspace() for c in item):
            fail(f'{name} 必须是非空且无空白字符串')
        return item

    mapping(value, {'executor', 'routes', 'roles'}, 'host')
    if value['executor'] != 'orchestration':
        fail('executor 必须为 orchestration')
    raw = value['routes']
    if not isinstance(raw, dict) or not raw:
        fail('routes 必须为非空映射')
    routes = {}
    for key, route in raw.items():
        text(key, 'route-id')
        mapping(route, ROUTE_FIELDS, f'routes.{key}')
        route = {field: text(route[field], f'{key}.{field}') for field in sorted(ROUTE_FIELDS)}
        if route['model'].lower() in abstract_models or any(c in route['model'] for c in '<>[]{}'):
            fail(f'{key}.model 必须是具体模型 ID')
        if route['effort'] not in efforts:
            fail(f'{key}.effort 无效')
        if catalog is not None:
            capability = catalog.get(key) if isinstance(catalog, dict) else None
            mapping(capability, {'agent-cli', 'provider', 'model', 'efforts'}, f'catalog.{key}')
            if any(capability[field] != route[field] for field in ('agent-cli', 'provider', 'model')):
                fail(f'catalog.{key} 路由不匹配')
            supported = capability['efforts']
            if not isinstance(supported, list) or not all(isinstance(e, str) and e in efforts for e in supported) or route['effort'] not in supported:
                fail(f'catalog.{key} 不支持 effort')
        routes[key] = route
    mapping(value['roles'], ROLES, 'roles')
    roles = {}
    for name, role in value['roles'].items():
        mapping(role, {'primary', 'fallback'}, f'roles.{name}')
        primary = text(role['primary'], f'{name}.primary')
        fallback = role['fallback']
        if not isinstance(fallback, list):
            fail(f'{name}.fallback 必须是列表')
        chain = [primary] + [text(key, f'{name}.fallback') for key in fallback]
        if len(set(chain)) != len(chain) or any(key not in routes for key in chain):
            fail(f'{name} 路由引用不存在或重复')
        roles[name] = {'primary': primary, 'fallback': list(fallback)}
    return {'executor': 'orchestration', 'routes': routes, 'roles': roles}


def resolve_host(host, role, tier):
    config_role = ('development-escalated' if tier == 'escalated' else 'development') if role == 'development' else ('supervisor-review' if role == 'review' else 'supervisor')
    selection = host['roles'][config_role]
    chain = [{'route-id': key, **host['routes'][key]} for key in [selection['primary'], *selection['fallback']]]
    result = {'host': 'orca', 'role': role, 'config-role': config_role,
              'context': 'current-session' if role == 'supervisor' else 'independent-subagent',
              'executor': 'orchestration', 'route-id': selection['primary'],
              'model': chain[0]['model'], 'effort': chain[0]['effort'], 'routes': chain}
    if role == 'development':
        result['tier'] = tier
    return result

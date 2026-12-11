#!/usr/bin/env python3
"""通用集成候选关联测试选择器（feature 收口使用，仓库无关）。

做什么：合并提交差异、暂存/未暂存差异及未跟踪文件，对扫描根下的 .py 建静态 import 图，
求变更模块的反向传递闭包；数据 / 配置文件查 dir-map 声明映射；得出受影响测试集（选择集）。

为什么按 AST 而不是 grep import：import 常写在函数体内（惰性导入），测试又常靠
`sys.path[:0] = [...]` 按裸模块名导入；这两种形态都由 ast.walk 全树扫描覆盖。

规则：
- 变更的是测试本身：直接入选。
- 变更的是 .py：模块 → 反向闭包里所有测试入选；字符串字面量里的脚本路径（.py/.sh 结尾）
  按「脚本引用」边处理。
- 变更的不是 .py（yaml/json/md/sh 等）：先查 dir-map（默认 <repo>/dev/scoped-map.yaml，
  数据路径 glob → 测试清单的声明式契约），命中即入选并视为可证明覆盖；
  未命中且属无行为消费者清单（仓库元信息 / dev/ / docs/）→ 不要求覆盖证明；
  否则退文本匹配（仅提示，不算可证明）。
- 已删除代码、解析失败、没有可证明覆盖的代码、存在动态加载点且变更模块无静态入边：
  输出 enumerable: false 与 execution_scope: ci-full-required。--run 对此输出 deferred，
  不在本机执行任何测试，也不提供全量兜底出口；延期部分由 CI full 或调用方 feature 级证据承接。
- 可枚举选择集先跑 direct 再跑 indirect；--budget-seconds 只限制 indirect，到点停发新项，
  在途项自然结束。已执行项全绿时输出 budget-partial 与完整延期分区，direct 不得延期。

用法：
  python3 scoped_select.py --repo <仓> [--config PATH] [--base REV | --changed F ...] [--list | --run]
      [--jobs N] [--timeout S] [--budget-seconds S] [--report PATH] [--map PATH]
      [--scan DIR ...] [--test-dir DIR] [--categories PATH]
  --categories：测试分类清单（可选），只读 `gate: helper` 分类的 tests 名单——helper 用例
      不进测试清单与选择集（它们由公开入口间接覆盖，单独执行会误报）。
退出码：--list 恒 0；--run 有失败即 1，deferred 恒 0。只依赖 Python 3.8+ 标准库。
"""
import argparse
import ast
import json
import re
import subprocess
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import agents_config
import globmatch

SKIP_PARTS = {'__pycache__', 'node_modules', '.git', '.venv', 'venv', 'dist', 'runs'}
# 目录名太泛，作文本匹配关键词会选中几乎所有测试。
GENERIC_DIRS = {'tools', 'skills', 'scripts', 'tests', 'docs', 'dev', 'method', 'protocol',
                'reports', 'references', 'configuration', 'missions', '.', ''}
DYNAMIC_CALLS = {'import_module', '__import__', 'run_path', 'run_module'}
# 无行为消费者、不需要覆盖证明的仓内文件（dir-map 映射优先于本清单）。
IGNORE_EXACT = {'.gitignore', '.gitattributes', '.editorconfig', 'LICENSE'}
IGNORE_PREFIX = ('dev/', 'docs/')
TEST_SUFFIX = {'.py', '.sh'}


def _git(repo, *args):
    return subprocess.run(['git', *args], cwd=repo, capture_output=True)


def default_base(repo):
    for upstream in ('main', 'origin/main', 'master'):
        result = _git(repo, 'merge-base', upstream, 'HEAD')
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.decode().strip()
    return 'HEAD~1'


def changed_files(repo, base):
    changed = set()
    for args in (('diff', '--name-only', '-z', '--no-renames', f'{base}..HEAD'),
                 ('diff', '--cached', '--name-only', '-z', '--no-renames', 'HEAD'),
                 ('diff', '--name-only', '-z', '--no-renames'),
                 ('ls-files', '--others', '--exclude-standard', '-z')):
        result = _git(repo, *args)
        if result.returncode != 0:
            raise RuntimeError(f'git {args[0]} 失败：{result.stderr.decode(errors="replace").strip()}')
        changed.update(p.decode('utf-8', errors='surrogateescape')
                       for p in result.stdout.split(b'\0') if p)
    return sorted(changed)


def scan_files(repo, scan_roots):
    """图节点：扫描根下的 .py。"""
    files = []
    for top in scan_roots:
        base = repo / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob('*.py')):
            rel = path.relative_to(repo)
            if SKIP_PARTS & set(rel.parts[:-1]):
                continue
            files.append(rel.as_posix())
    return files


def test_files(repo, test_dir):
    """测试清单：test-dir 下的 .py / .sh（相对 test-dir 的名字）。"""
    base = repo / test_dir
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir()
                  if p.is_file() and p.suffix in TEST_SUFFIX)


def module_keys(rel):
    parts = list(Path(rel).with_suffix('').parts)
    if parts[-1] == '__init__':
        parts = parts[:-1]
    keys = []
    for i in range(len(parts) - 1, -1, -1):
        if not all(p.isidentifier() for p in parts[i:]):
            break
        keys.append('.'.join(parts[i:]))
    return keys


class Graph:
    def __init__(self, repo, files):
        self.repo = repo
        self.index = {}
        for rel in files:
            for key in module_keys(rel):
                self.index.setdefault(key, set()).add(rel)
        self.by_base = {}
        for rel in files:
            self.by_base.setdefault(Path(rel).name, set()).add(rel)
        self.edges = {rel: set() for rel in files}
        self.dynamic = {}
        self.parse_errors = {}
        for rel in files:
            self._scan(rel)
        self.reverse = {}
        for src, dsts in self.edges.items():
            for dst in dsts:
                if src != dst:
                    self.reverse.setdefault(dst, set()).add(src)

    def _targets(self, dotted):
        found = set()
        parts = dotted.split('.')
        for i in range(len(parts), 0, -1):
            found |= self.index.get('.'.join(parts[:i]), set())
        return found

    def _relative(self, rel, level, module):
        base = (self.repo / rel).parent
        for _ in range(level - 1):
            base = base.parent
        target = base.joinpath(*module.split('.')) if module else base
        found = set()
        for cand in (target.with_suffix('.py'), target / '__init__.py'):
            try:
                r = cand.relative_to(self.repo).as_posix()
            except ValueError:
                continue
            if r in self.edges:
                found.add(r)
        return found

    def _scan(self, rel):
        try:
            tree = ast.parse((self.repo / rel).read_text(encoding='utf-8'), filename=rel)
        except (SyntaxError, UnicodeDecodeError, OSError) as exc:
            self.parse_errors[rel] = type(exc).__name__
            return
        deps = self.edges[rel]
        Import = ast.Import
        ImportFrom = ast.ImportFrom
        Call = ast.Call
        Constant = ast.Constant
        index = self.index
        for node in ast.walk(tree):
            ntype = type(node)
            if ntype is Import:
                for alias in node.names:
                    deps |= self._targets(alias.name)
            elif ntype is ImportFrom:
                if node.level:
                    deps |= self._relative(rel, node.level, node.module or '')
                    for alias in node.names:
                        deps |= self._relative(rel, node.level,
                                               '.'.join(filter(None, [node.module, alias.name])))
                elif node.module:
                    deps |= self._targets(node.module)
                    mod = node.module
                    for alias in node.names:
                        hits = index.get(f'{mod}.{alias.name}')
                        if hits:
                            deps |= hits
            elif ntype is Call:
                self._call(rel, node, deps)
            elif ntype is Constant:
                val = node.value
                if type(val) is str and len(val) <= 300 and (val.endswith('.py') or val.endswith('.sh')):
                    deps |= self._script_ref(val)
        deps.discard(rel)

    def _call(self, rel, node, deps):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', None)
        if name not in DYNAMIC_CALLS:
            return
        arg = node.args[0] if node.args else None
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            if name == 'run_path':
                deps |= self._script_ref(arg.value)
            else:
                deps |= self._targets(arg.value)
        else:
            self.dynamic.setdefault(rel, []).append(f'{name}(非字面量) 行 {node.lineno}')

    def _script_ref(self, text):
        if not text.endswith(('.py', '.sh')) or len(text) > 300:
            return set()
        hits = self.by_base.get(Path(text).name, set())
        if '/' in text:
            tail = text.lstrip('./')
            hits = {h for h in hits if h.endswith(tail)}
        return set(hits)

    def reverse_closure(self, seeds):
        seen, stack = set(seeds), list(seeds)
        reverse = self.reverse
        while stack:
            for parent in reverse.get(stack.pop(), ()):
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return seen

    def incoming(self, rel):
        return bool(self.reverse.get(rel))


def text_matches(repo, test_dir, tests, changed_rel, text_cache=None):
    needles = [Path(changed_rel).name]
    parent = Path(changed_rel).parent.name
    if parent not in GENERIC_DIRS:
        needles.append(parent)
    patterns = [re.compile(r'(?<![\w.-])' + re.escape(n) + r'(?![\w-])') for n in needles]
    hit = []
    for name in tests:
        if text_cache is not None and name in text_cache:
            text = text_cache[name]
        else:
            text = (repo / test_dir / name).read_text(encoding='utf-8', errors='replace')
            if text_cache is not None:
                text_cache[name] = text
        if any(pat.search(text) for pat in patterns):
            hit.append(name)
    return hit


def load_dir_map(path):
    """读 dir-map（- glob: / tests: / - name 扁平结构）；文件缺失返回空表。"""
    if not path.is_file():
        return []
    entries, current, in_tests = [], None, False
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.split('#', 1)[0].rstrip()
        if not line.strip():
            continue
        m = re.match(r'^- glob:\s*["\']?(.+?)["\']?\s*$', line.strip())
        if m:
            current = {'glob': m.group(1), 'tests': []}
            entries.append(current)
            in_tests = False
            continue
        if line.strip() == 'tests:':
            in_tests = True
            continue
        m = re.match(r'^-\s+(\S+)\s*$', line.strip())
        if m and in_tests and current is not None:
            current['tests'].append(m.group(1).strip("\"'"))
    return entries


def _extract_helpers_from_mapping(data):
    helpers = set()
    if not isinstance(data, dict):
        return helpers
    cats = data.get('categories')
    entries = list(cats.values()) if isinstance(cats, dict) else (cats if isinstance(cats, list) else [])
    for cfg in entries:
        if not isinstance(cfg, dict):
            continue
        if str(cfg.get('gate') or '').strip() != 'helper':
            continue
        tests = cfg.get('tests')
        if isinstance(tests, list):
            for item in tests:
                text = str(item).strip()
                if text:
                    helpers.add(text)
        elif isinstance(tests, str) and tests.strip():
            helpers.add(tests.strip())
    return helpers


def _load_helper_tests_fallback(lines):
    helpers = set()
    in_categories = False
    cat_indent = None
    block_indent = None
    block_gate = None
    block_tests = []
    in_tests = False
    tests_indent = None

    def flush():
        nonlocal block_gate, block_tests, in_tests, tests_indent
        if block_gate == 'helper':
            helpers.update(block_tests)
        block_gate = None
        block_tests = []
        in_tests = False
        tests_indent = None

    for raw in lines:
        line = raw.split('#', 1)[0].rstrip()
        stripped = line.strip()
        if not stripped or stripped in ('---', '...'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        if not in_categories:
            if stripped == 'categories:':
                in_categories = True
                cat_indent = indent
            continue
        if indent <= cat_indent:
            flush()
            in_categories = (stripped == 'categories:')
            if in_categories:
                cat_indent = indent
            block_indent = None
            continue
        if block_indent is None or indent <= block_indent:
            flush()
            block_indent = indent
            if re.search(r'gate:\s*["\']?helper["\']?', stripped):
                m_tests = re.search(r'tests:\s*\[([^\]]*)\]', stripped)
                if m_tests:
                    helpers.update(
                        t.strip().strip("\"'")
                        for t in m_tests.group(1).split(',')
                        if t.strip()
                    )
                    block_indent = None
            continue
        if in_tests:
            m_item = re.match(r'^-\s+(\S+)\s*$', stripped)
            if m_item and indent >= tests_indent:
                block_tests.append(m_item.group(1).strip("\"'"))
                continue
            if indent <= tests_indent:
                in_tests = False
                tests_indent = None
        m_gate = re.match(r'^gate:\s*["\']?([^"\'\s,}]+)["\']?\s*$', stripped)
        if m_gate:
            block_gate = m_gate.group(1)
            continue
        m_inline_tests = re.match(r'^tests:\s*\[([^\]]*)\]\s*$', stripped)
        if m_inline_tests:
            block_tests.extend(
                t.strip().strip("\"'")
                for t in m_inline_tests.group(1).split(',')
                if t.strip()
            )
            continue
        if stripped == 'tests:':
            in_tests = True
            tests_indent = indent
    flush()
    return helpers


def load_helper_tests(path):
    """读分类清单中 gate: helper 的 tests 名单（块式与内联 {gate: helper, tests: [...]} 两种形态，
    键序无关）；文件缺失或解析不到返回空集。helper 用例由公开入口间接覆盖，不进测试清单。"""
    if not path or not path.is_file():
        return set()
    text = path.read_text(encoding='utf-8')
    lines = text.splitlines()
    # Strip optional leading YAML document marker before strict subset parsing.
    cleaned_lines = []
    seen_content = False
    for line in lines:
        s = line.strip()
        if not seen_content and s == '---':
            continue
        if s == '...':
            break
        if s and not s.startswith('#'):
            seen_content = True
        cleaned_lines.append(line)
    try:
        parsed = agents_config.parse_yaml_subset('\n'.join(cleaned_lines))
        if isinstance(parsed, dict):
            return _extract_helpers_from_mapping(parsed)
    except agents_config.ConfigError:
        pass
    return _load_helper_tests_fallback(lines)


def _normalize_test_name(entry, test_dir):
    norm = str(entry).strip().replace('\\', '/')
    if norm.startswith('./'):
        norm = norm[2:]
    prefix = str(test_dir or '').strip('/').replace('\\', '/')
    if prefix and prefix != '.' and norm.startswith(prefix + '/'):
        norm = norm[len(prefix) + 1:]
    return norm


def _resolve_repo_path(repo, raw):
    path = Path(raw)
    return path if path.is_absolute() else (repo / path)


def load_agents_config(repo, config_arg=None):
    """加载 agents-config.md；显式指定 --config 时缺失/非法 fail-closed，自动探测仅在合法 v2 时生效。"""
    if config_arg:
        cfg_path = _resolve_repo_path(repo, config_arg)
        if not cfg_path.is_file():
            raise RuntimeError(f'配置文件不存在：{cfg_path}')
        try:
            return agents_config.load(cfg_path)
        except (agents_config.ConfigError, OSError, UnicodeError) as exc:
            raise RuntimeError(f'配置文件解析失败（{cfg_path}）：{exc}')
    default_cfg = repo / 'dev' / 'agents-config.md'
    if default_cfg.is_file():
        try:
            return agents_config.load(default_cfg)
        except (agents_config.ConfigError, OSError, UnicodeError):
            return {}
    return {}


def _static_dir_prefix(glob_pattern):
    parts = []
    for part in str(glob_pattern).strip().replace('\\', '/').split('/'):
        if not part or part == '.':
            continue
        if any(ch in part for ch in '*?['):
            break
        parts.append(part)
    return '/'.join(parts) if parts else None


def discover_test_dir(repo, config=None):
    """优先从 agents-config.md verify-policy.test-change 探测存在的测试目录，否则依次回退标准目录。"""
    repo = Path(repo).resolve()
    candidates = []
    vp = (config or {}).get('verify-policy') or {}
    tc = vp.get('test-change')
    if isinstance(tc, list):
        for pat in tc:
            prefix = _static_dir_prefix(pat)
            if prefix and prefix not in candidates:
                candidates.append(prefix)
    for fallback in ('tools/tests', 'skills/shared/scripts/tests', 'tests', 'test'):
        if fallback not in candidates:
            candidates.append(fallback)
    for cand in candidates:
        if (repo / cand).is_dir():
            return cand
    return 'tools/tests'


def dir_map_matches(entries, changed_rel):
    hit = []
    for e in entries:
        g = e['glob']
        if globmatch.match_any(changed_rel, (g,)):
            hit.extend(e['tests'])
    return hit


def select(repo, changed, scan_roots=('tools', 'skills'), test_dir='tools/tests', map_path=None,
           categories_path=None):
    """返回选择结果字典（不执行）。"""
    repo = Path(repo).resolve()
    test_dir_norm = str(test_dir).strip('/').replace('\\', '/') or 'tools/tests'
    raw_helpers = load_helper_tests(categories_path or (repo / 'tools' / 'test_categories.yaml'))
    helpers = {_normalize_test_name(h, test_dir_norm) for h in raw_helpers if h}
    tests = [t for t in test_files(repo, test_dir_norm) if t not in helpers]
    test_set = set(tests)
    test_rels = {f'{test_dir_norm}/{t}' if test_dir_norm != '.' else t for t in tests}
    dir_map = load_dir_map(map_path or (repo / 'dev' / 'scoped-map.yaml'))
    # Defer/skip full-repo AST graph construction when no existing .py file changed.
    graph = None
    if any(rel.endswith('.py') and (repo / rel).is_file() for rel in changed):
        files = scan_files(repo, scan_roots)
        if any(rel in files for rel in changed if rel.endswith('.py')):
            graph = Graph(repo, files)
    direct, seeds, text, mapped, reasons = set(), set(), {}, {}, []
    uncertain = []
    test_text_cache = {}
    for rel in changed:
        path = repo / rel
        if rel in test_rels:
            direct.add(Path(rel).name)
        if graph is not None and rel in graph.edges:
            seeds.add(rel)
        elif rel not in test_rels:
            hits = dir_map_matches(dir_map, rel)
            if hits:
                valid_hits, missing_hits, helper_hits = [], [], []
                for raw_name in hits:
                    norm_name = _normalize_test_name(raw_name, test_dir_norm)
                    if norm_name in helpers:
                        helper_hits.append(raw_name)
                    elif norm_name in test_set:
                        mapped.setdefault(norm_name, []).append(rel)
                        valid_hits.append(norm_name)
                    else:
                        missing_hits.append(raw_name)
                if missing_hits:
                    uncertain.append(f'{rel}: dir-map 引用的测试不存在：' + '、'.join(sorted(set(missing_hits))))
                elif not valid_hits:
                    uncertain.append(f'{rel}: dir-map 命中的测试均被 helper 过滤或为空：'
                                     + '、'.join(sorted(set(helper_hits))))
            elif rel in IGNORE_EXACT or rel.startswith(IGNORE_PREFIX):
                pass
            else:
                for name in text_matches(repo, test_dir_norm, tests, rel, text_cache=test_text_cache):
                    text.setdefault(name, []).append(rel)
                # Text matching is a hint, never proof of complete coverage.
                uncertain.append(f'{rel}: 静态图外且未命中 dir-map' + ('（已删除）' if not path.exists() else ''))
        if rel.endswith('.py') and not path.is_file():
            uncertain.append(f'{rel}: 已删除代码')
    closure = graph.reverse_closure(seeds) if (graph is not None and seeds) else set()
    by_import = {Path(r).name for r in closure if r in test_rels}
    selected = sorted(direct | by_import | set(mapped) | set(text))
    unreferenced = sorted(s for s in seeds if s not in test_rels and not graph.incoming(s)) if graph is not None else []
    parse_errors = graph.parse_errors if graph is not None else {}
    dynamic_sites = graph.dynamic if graph is not None else {}
    enumerable = not uncertain and not parse_errors
    reasons.extend(uncertain)
    if parse_errors:
        reasons.append('源码解析失败：' + '、'.join(sorted(parse_errors)))
    if graph is not None and seeds:
        covered = set(test_rels)
        stack = list(test_rels)
        edges = graph.edges
        while stack:
            for dependency in edges.get(stack.pop(), ()):
                if dependency not in covered:
                    covered.add(dependency)
                    stack.append(dependency)
        uncovered = sorted(seeds - covered)
    else:
        uncovered = []
    if uncovered:
        enumerable = False
        reasons.append('代码变更没有可证明的测试覆盖：' + '、'.join(uncovered))
    if unreferenced and dynamic_sites:
        enumerable = False
        sites = sorted(dynamic_sites)
        reasons.append('变更模块无静态入边，且仓库存在无法静态确定目标的动态加载点：'
                       + '、'.join(unreferenced) + ' ← 动态点位于 ' + '、'.join(sites[:8]))
    if not selected:
        reasons.append('没有任何测试命中变更文件')
    return {'changed': list(changed), 'selected': selected, 'total': len(tests),
            'ratio': round(len(selected) / len(tests), 4) if tests else 0.0,
            'enumerable': enumerable, 'reasons': reasons,
            'counts': {'direct': len(direct), 'import_closure': len(by_import - direct),
                       'dir_map': len(set(mapped) - by_import - direct),
                       'text_match': len(set(text) - by_import - direct - set(mapped))},
            'direct': sorted(direct),
            'dir_map': {k: sorted(v) for k, v in sorted(mapped.items())
                        if k not in by_import and k not in direct},
            'text_match': {k: sorted(v) for k, v in sorted(text.items())
                           if k not in by_import and k not in direct and k not in mapped},
            'dynamic_sites': {k: v for k, v in sorted(dynamic_sites.items())}}


def run_tests(repo, test_dir, names, jobs, timeout):
    """通用执行：每个测试一个子进程（.py 用当前解释器、.sh 用 bash），并行 jobs。"""
    def one(name):
        cmd = [sys.executable, name] if name.endswith('.py') else ['bash', name]
        try:
            r = subprocess.run(cmd, cwd=repo / test_dir, capture_output=True, timeout=timeout)
            return {'name': name, 'exit': r.returncode}
        except subprocess.TimeoutExpired:
            return {'name': name, 'exit': 'timeout'}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        ran = list(pool.map(one, names))
    return ran


def run_tests_with_budget(repo, test_dir, names, jobs, timeout, budget_seconds, clock=time.monotonic):
    """预算到点只停发新项；在途项照常结束，未启动项完整返回为 deferred。"""
    started = clock()
    remaining = iter(names)
    pending = {}
    completed = {}
    exhausted = False

    def one(name):
        cmd = [sys.executable, name] if name.endswith('.py') else ['bash', name]
        try:
            r = subprocess.run(cmd, cwd=repo / test_dir, capture_output=True, timeout=timeout)
            return {'name': name, 'exit': r.returncode}
        except subprocess.TimeoutExpired:
            return {'name': name, 'exit': 'timeout'}

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        while len(pending) < jobs:
            try:
                name = next(remaining)
            except StopIteration:
                exhausted = True
                break
            pending[pool.submit(one, name)] = name
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                name = pending.pop(future)
                completed[name] = future.result()
            while len(pending) < jobs and not exhausted:
                if clock() - started >= budget_seconds:
                    exhausted = True
                    break
                try:
                    name = next(remaining)
                except StopIteration:
                    exhausted = True
                    break
                pending[pool.submit(one, name)] = name
    deferred = list(remaining)
    ran = [completed[name] for name in names if name in completed]
    return ran, deferred, clock() - started


def revision(repo, rev):
    result = _git(repo, 'rev-parse', rev)
    return result.stdout.decode().strip() if result.returncode == 0 else None


def emit_result(result, report_path=None):
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(text + '\n', encoding='utf-8')
    print(text)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog='scoped_select.py',
        description='通用集成候选关联测试选择器：import 反向闭包 + dir-map 数据映射；不可枚举默认延期')
    ap.add_argument('--repo', default='.', help='仓库根（默认当前目录）')
    ap.add_argument('--config', help='agents-config.md 路径（未指定时若 <repo>/dev/agents-config.md 存在则自动加载）')
    ap.add_argument('--base', help='比较基线 rev，默认 main 与 HEAD 的 merge-base')
    ap.add_argument('--changed', action='append', default=[], help='直接给变更文件（可重复），不读 git diff')
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--list', action='store_true', help='只列选择集（默认）')
    mode.add_argument('--run', action='store_true', help='并行执行集成候选的关联测试选择集')
    ap.add_argument('--jobs', type=int, default=6, help='并发数，默认 6')
    ap.add_argument('--timeout', type=int, default=300, help='单项超时秒数，默认 300')
    ap.add_argument('--budget-seconds', type=float, default=None,
                    help='间接闭包墙钟预算秒数；0 不限（未指定时优先取 agents-config.md 的 verify-budget-seconds）')
    ap.add_argument('--report', help='机器报告输出路径（相对 --repo）；同时仍打印到 stdout')
    ap.add_argument('--map', dest='map_path', help='dir-map 路径（未指定时优先取 selection-map，否则 <repo>/dev/scoped-map.yaml）')
    ap.add_argument('--scan', action='append', default=[], help='import 图扫描根（可重复，默认 tools skills 及探测到的测试目录）')
    ap.add_argument('--test-dir', default=None, help='测试目录（未指定时优先从 agents-config.md 或标准目录自动探测）')
    ap.add_argument('--categories', help='测试分类清单路径（未指定时优先取 categories-file，否则探测 <repo>/tools/test_categories.yaml）')
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve()
    try:
        config = load_agents_config(repo, args.config)
    except RuntimeError as exc:
        print(f'scoped_select: {exc}', file=sys.stderr)
        return 2

    fc = config.get('feature-closeout') or {}
    vp = config.get('verify-policy') or {}
    gs = vp.get('gate-scope') or {}

    if args.budget_seconds is not None:
        budget_seconds = args.budget_seconds
    elif fc.get('verify-budget-seconds') is not None:
        budget_seconds = float(fc['verify-budget-seconds'])
    else:
        budget_seconds = 0
    if budget_seconds < 0:
        ap.error('--budget-seconds 须 ≥ 0')

    test_dir = args.test_dir if args.test_dir is not None else discover_test_dir(repo, config)
    if args.scan:
        scan_roots = tuple(args.scan)
    else:
        roots = ['tools', 'skills']
        top = Path(test_dir).parts[0] if Path(test_dir).parts else ''
        if top and top not in roots and top != '.':
            roots.append(test_dir)
        scan_roots = tuple(roots)

    raw_map = args.map_path or fc.get('selection-map')
    map_path = _resolve_repo_path(repo, raw_map) if raw_map else None
    raw_categories = args.categories or gs.get('categories-file')
    categories = _resolve_repo_path(repo, raw_categories) if raw_categories else None
    report_path = _resolve_repo_path(repo, args.report) if args.report else None
    if args.changed:
        base, changed = None, sorted(args.changed)
    else:
        base = args.base or default_base(repo)
        changed = changed_files(repo, base)
    result = {'schema': 'scoped-selection/v1', 'base': base,
              **select(repo, changed, scan_roots, test_dir, map_path, categories)}
    result['execution_scope'] = ('ci-full-required' if not result['enumerable'] else
                                 'selected' if result['selected'] else 'empty')

    if not args.run:
        emit_result(result, report_path)
        return 0

    result['commit'] = revision(repo, 'HEAD')
    result['tree'] = revision(repo, 'HEAD^{tree}')
    result['budget_seconds'] = budget_seconds
    if not result['enumerable']:
        # 闭包不可证明时不执行，延期部分由 CI full 或调用方 feature 级证据承接。
        result['deferred'] = 'closure-incomplete'
        result['ran'] = []
        emit_result(result, report_path)
        return 0

    names = result['selected']
    direct = [name for name in names if name in set(result['direct'])]
    indirect = [name for name in names if name not in set(result['direct'])]
    started = time.monotonic()
    ran = run_tests(repo, test_dir, direct, max(1, args.jobs), args.timeout)
    if budget_seconds > 0:
        indirect_ran, deferred_tests, indirect_seconds = run_tests_with_budget(
            repo, test_dir, indirect, max(1, args.jobs), args.timeout,
            budget_seconds)
        result['indirect_elapsed_seconds'] = round(indirect_seconds, 3)
    else:
        indirect_ran = run_tests(repo, test_dir, indirect, max(1, args.jobs), args.timeout)
        deferred_tests = []
    ran.extend(indirect_ran)
    result['elapsed_seconds'] = round(time.monotonic() - started, 3)
    result['ran'] = ran
    result['deferred_tests'] = deferred_tests
    result['broken'] = [r['name'] for r in ran if r['exit'] != 0]
    if deferred_tests:
        result['execution_scope'] = 'selected-partial'
        result['stop_reason'] = 'time-budget'
        if not result['broken']:
            result['deferred'] = 'budget-partial'
    emit_result(result, report_path)
    return 1 if result['broken'] else 0


if __name__ == '__main__':
    sys.exit(main())

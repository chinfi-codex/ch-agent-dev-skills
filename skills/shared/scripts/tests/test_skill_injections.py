#!/usr/bin/env python3
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILLS = Path(__file__).resolve().parents[3]
REPO = SKILLS.parent
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agents_config as ac
import feature_closeout as fc
import spec_tree as st


class SkillInjectionTest(unittest.TestCase):
    def test_every_question_component_loads_human_readable_contract(self):
        covered = 0
        for template in SKILLS.glob("*/SKILL.md.tmpl"):
            text = template.read_text(encoding="utf-8")
            if "- AskUserQuestion" not in text:
                continue
            covered += 1
            self.assertIn("{{ASK_FORMAT}}", text, template)
        self.assertGreaterEqual(covered, 5)

    def test_implement_uses_focused_execution_contracts(self):
        template = (SKILLS / "implement" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertNotIn("{{SUPERVISION_LOOP}}", template)
        for fragment in ("PROGRESS_EVENTS", "HUMAN_DECISION", "DISPATCH_PROTOCOL", "DEV_CONFIG"):
            self.assertNotIn("{{" + fragment + "}}", template)
        self.assertIn("../shared/fragments/human-decision.md", template)

    def test_generated_documents_match_templates_and_fragments(self):
        result = subprocess.run(
            ["node", "--experimental-strip-types", str(SKILLS / "scripts" / "gen-skill-docs.ts"), "--check"],
            cwd=REPO,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_how_references_are_available(self):
        template = (SKILLS / "how" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("references/explorer-prompt.md", template)
        self.assertIn("references/explainer-prompt.md", template)
        self.assertNotIn("grok-", template)
        for reference in ("explorer-prompt.md", "explainer-prompt.md"):
            self.assertTrue((SKILLS / "how" / "references" / reference).is_file())

    def test_why_preserves_seven_sources_confidence_and_planning_constraints(self):
        template = (SKILLS / "why" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        for term in ("Source control", "Issue / ticket", "Long-form documents", "Real-time team chat",
                     "Infrastructure observability", "Error / exception tracking", "Product analytics warehouse",
                     "Direct / Supported / Inferred / Speculative / Unknown",
                     "Preserve / Change / Avoid / Risk", "references/epistemics.md",
                     "references/investigator-prompt.md", "references/synthesizer-prompt.md"):
            self.assertIn(term, template)
        self.assertIn("agent mode", template)
        self.assertIn("本地无 PR", template)
        for source in ("code-archaeology.md", "linear.md", "notion.md", "slack.md",
                       "datadog.md", "sentry.md", "databricks.md", "incident-postmortem.md"):
            self.assertTrue((SKILLS / "why" / "references" / "sources" / source).is_file(), source)

    def test_how_why_are_distributed_and_feed_tech_spec(self):
        sh = (REPO / "sync.sh").read_text(encoding="utf-8")
        ps1 = (REPO / "sync.ps1").read_text(encoding="utf-8")
        self.assertRegex(sh, r"FLAT_ITEMS=\([^\n]*\bhow\b[^\n]*\bwhy\b")
        self.assertIn('"how","why"', ps1)
        tech_spec = (SKILLS / "tech-spec" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        for term in ("/how", "/why", "base + graft", "usage-first", "arch_check.py validate", "redesign"):
            self.assertIn(term, tech_spec)

    def test_arch_check_fragment_is_wired_into_development_skills(self):
        generator = (SKILLS / "scripts" / "gen-skill-docs.ts").read_text(encoding="utf-8")
        self.assertIn('ARCH_CHECK: "arch-check.md"', generator)
        self.assertTrue((SKILLS / "shared" / "fragments" / "arch-check.md").is_file())
        self.assertFalse((SKILLS / "shared" / "fragments" / "architecture-graph.md").exists())
        for name in ("tech-spec", "issue-split", "implement", "review", "ai-review"):
            template = (SKILLS / name / "SKILL.md.tmpl").read_text(encoding="utf-8")
            self.assertIn("{{ARCH_CHECK}}", template, name)
        pd_plan = (SKILLS / "pd-plan" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertNotIn("{{ARCH_CHECK}}", pd_plan)
        self.assertNotIn("{{ARCHITECTURE_GRAPH}}", generator)

    def test_experience_library_is_rule_only_and_consumed(self):
        experience = (SKILLS / "shared" / "templates" / "experience.md").read_text(encoding="utf-8")
        for term in ("规则ID", "触发场景", "经验细则", "检查点", "适用模块"):
            self.assertIn(term, experience)
        for historical_header in ("| 日期 |", "| 复现次数 |", "| 最后复现 |", "| 最后核实 |"):
            self.assertNotIn(historical_header, experience)

        preamble = (SKILLS / "shared" / "fragments" / "preamble.md").read_text(encoding="utf-8")
        self.assertIn("需求阶段经验", preamble)
        self.assertIn("不读通用级文件", preamble)
        for name in ("tech-spec", "issue-split", "implement", "ai-review"):
            template = (SKILLS / name / "SKILL.md.tmpl").read_text(encoding="utf-8")
            self.assertIn("开发阶段经验", template, name)
        review = (SKILLS / "review" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        for term in ("经验库变更清单", "引入", "退役", "不写日期"):
            self.assertIn(term, review)

    def test_sync_never_rewrites_generated_documents_implicitly(self):
        sh = (REPO / "sync.sh").read_text(encoding="utf-8")
        ps1 = (REPO / "sync.ps1").read_text(encoding="utf-8")
        self.assertIn('gen-skill-docs.ts" --check', sh)
        self.assertIn('gen-skill-docs.ts") --check', ps1)
        self.assertIn("POSIX-only", ps1)
        self.assertIn("__pycache__", sh)
        self.assertIn("__pycache__", ps1)

    def test_templates_match_downstream_script_parsers(self):
        templates = SKILLS / "shared" / "templates"
        prd_ids = fc._ac_ids(templates / "prd.md", "端到端验收场景")
        self.assertEqual(prd_ids, {"AC-01", "AC-02"})
        cr_ids = fc._ac_ids(templates / "change-request.md", "Delta 验收场景")
        self.assertEqual(cr_ids, {"AC-D01"})
        spec_entries = st.parse_tree((templates / "tech-spec.md").read_text(encoding="utf-8"))
        self.assertIsNotNone(spec_entries)
        self.assertEqual(
            [entry["path"] for entry in spec_entries],
            ["services/order/order_service.py", "tests/order/test_order_close.py"],
        )

    def test_prd_and_tech_spec_enforce_necessity_and_anti_overengineering(self):
        rules = (SKILLS / "shared" / "fragments" / "doc-writing-rules.md").read_text(encoding="utf-8")
        self.assertIn("实用与必要性优先", rules)
        self.assertIn("单边界校验", rules)

        prd_skill = (SKILLS / "prd" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        prd_tpl = (SKILLS / "shared" / "templates" / "prd.md").read_text(encoding="utf-8")
        for term in ("spec_tier", "必要性删减闸门", "刻意简化项", "Simplicity & Necessity", "### 端到端验收场景"):
            self.assertIn(term, prd_skill)
        for term in ("spec_tier", "刻意简化项", "### 端到端验收场景", "非核心失败归类"):
            self.assertIn(term, prd_tpl)

        tech_skill = (SKILLS / "tech-spec" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        tech_tpl = (SKILLS / "shared" / "templates" / "tech-spec.md").read_text(encoding="utf-8")
        for term in ("spec_tier", "Simplicity Gate", "单边界校验", "Fail Fast", "刻意不做的设计", "需求覆盖映射"):
            self.assertIn(term, tech_skill)
        for term in ("spec_tier", "### 1.2 需求覆盖映射表", "刻意不做的设计", "跨模块硬约束", "关键守卫谓词"):
            self.assertIn(term, tech_tpl)

    def test_project_intent_and_recall_are_wired(self):
        generator = (SKILLS / "scripts" / "gen-skill-docs.ts").read_text(encoding="utf-8")
        self.assertIn('PROJECT_INTENT: "project-intent.md"', generator)
        self.assertTrue((SKILLS / "shared" / "fragments" / "project-intent.md").is_file())
        self.assertTrue((SKILLS / "shared" / "templates" / "project-intent.md").is_file())
        for name in ("ceo-office", "pd-plan", "prd", "issue", "tech-spec", "ai-review", "review"):
            template = (SKILLS / name / "SKILL.md.tmpl").read_text(encoding="utf-8")
            self.assertIn("{{PROJECT_INTENT}}", template, name)

        sh = (REPO / "sync.sh").read_text(encoding="utf-8")
        ps1 = (REPO / "sync.ps1").read_text(encoding="utf-8")
        self.assertRegex(sh, r"FLAT_ITEMS=\([^\n]*\brecall\b")
        self.assertIn('"recall"', ps1)
        recall = (SKILLS / "recall" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("session_recall.py", recall)
        self.assertIn("intent_distill.py", recall)
        self.assertIn("references/intent-distill-prompt.md", recall)
        self.assertIn("不依赖 `session-title.json`", recall)
        self.assertTrue((SKILLS / "recall" / "references" / "intent-distill-prompt.md").is_file())

    def test_test_anti_bloat_governance_is_wired_across_skills_and_templates(self):
        dev_config = (SKILLS / "shared" / "fragments" / "dev-config.md").read_text(encoding="utf-8")
        self.assertIn("append-only", dev_config)
        self.assertIn("[临时]", dev_config)
        self.assertIn("verify_issue.py red --selector", dev_config)

        tech_spec = (SKILLS / "tech-spec" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("[新增|修改|删除|临时]", tech_spec)
        self.assertIn("lifecycle: removed", tech_spec)

        issue_split = (SKILLS / "issue-split" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("test_plan_summary", issue_split)
        self.assertIn("[临时]", issue_split)

        implement = (SKILLS / "implement" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("append-only", implement)
        self.assertIn("--selector", implement)
        self.assertIn("registered-at", implement)

        ai_review = (SKILLS / "ai-review" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("test_disposition", ai_review)
        self.assertIn("declared-retire", ai_review)

        quarantine = (SKILLS / "shared" / "templates" / "quarantine-list.yaml").read_text(encoding="utf-8")
        self.assertIn("registered-at:", quarantine)

    def test_issue_template_frontmatter_parses_cleanly_and_points_to_step3(self):
        issue_tpl = SKILLS / "shared" / "templates" / "issue.md"
        text = issue_tpl.read_text(encoding="utf-8")
        fm = ac.read_frontmatter(issue_tpl)
        self.assertEqual(fm["issue-id"], "issue-001")
        self.assertEqual(fm["status"], "proposed")
        self.assertEqual(fm["declared-scope"], [])
        self.assertIn("/implement Step 3", text)
        self.assertNotIn("/implement Step 5", text)
        # Writing-cost note must appear after closing frontmatter fence, never inside it.
        first_fence = text.find("---")
        second_fence = text.find("\n---", first_fence + 3)
        self.assertGreater(second_fence, 0)
        self.assertNotIn("> 写作成本", text[:second_fence])
        self.assertIn("> 写作成本", text[second_fence:])

    def test_scheme_b_sequential_run_candidate_before_ai_review_and_anchor_contract(self):
        loop = (SKILLS / "shared" / "fragments" / "supervision-loop.md").read_text(encoding="utf-8")
        modes = (SKILLS / "shared" / "references" / "closeout-modes.md").read_text(encoding="utf-8")
        closeout_tpl = (SKILLS / "shared" / "templates" / "feature-closeout.md").read_text(encoding="utf-8")
        implement = (SKILLS / "implement" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        ai_review = (SKILLS / "ai-review" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        review_tpl = (SKILLS / "shared" / "templates" / "dev-review-report.md").read_text(encoding="utf-8")

        for doc in (loop, modes, closeout_tpl, implement):
            self.assertNotIn("并行发起", doc)
            self.assertNotIn("∥ run-candidate", doc)
            self.assertNotIn("与独立评审并行", doc)
            self.assertNotIn("与候选复跑并行", doc)

        self.assertIn("freeze → run-candidate → 统一 /ai-review", implement)
        self.assertIn("candidate-verification.json", ai_review)
        self.assertIn("all-passed == true", ai_review)
        self.assertIn("必须包含 `#`", ai_review)
        self.assertIn("必须包含 `#`", review_tpl)
        self.assertIn("candidate-verification.json", review_tpl)

    def test_repo_fast_gate_uses_no_bytecode_flag_when_isolated(self):
        cfg_path = REPO / "dev" / "agents-config.md"
        if not cfg_path.is_file():
            self.skipTest("dev/agents-config.md not present in checkout")
        cfg = ac.load(cfg_path)
        fast_cmd = cfg["quality-gate"]["fast"]
        if "python3 -I" in fast_cmd:
            self.assertRegex(fast_cmd, r"python3\s+(?:-[A-Za-z]*I[A-Za-z]*B|-[A-Za-z]*B[A-Za-z]*I|-I\s+-B|-B\s+-I)\b")

    def test_host_dispatch_and_scoped_select_docs_aligned(self):
        setup_dev = (SKILLS / "setup-dev" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        implement = (SKILLS / "implement" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        loop = (SKILLS / "shared" / "fragments" / "supervision-loop.md").read_text(encoding="utf-8")
        modes = (SKILLS / "shared" / "references" / "closeout-modes.md").read_text(encoding="utf-8")

        for host in ("codex", "claude-code", "zcode", "dsh", "antigravity", "orca"):
            self.assertIn(host, setup_dev)
        self.assertIn("render --check --config ./dev/agents-config.md --host", setup_dev)
        self.assertIn("render --check --config ./dev/agents-config.md --host", implement)
        self.assertIn("orca / antigravity", setup_dev)
        self.assertIn("orca / antigravity", implement)
        for doc in (loop, modes):
            self.assertIn("scoped_select.py --repo", doc)
            self.assertIn("--config ./dev/agents-config.md", doc)
            self.assertIn("--test-dir", doc)
            self.assertIn("--scan", doc)

    def test_bashless_product_skills_use_doc_fragments_without_dev_script_leakage(self):
        doc_skills = ("pd-plan", "prd", "pd-review", "ceo-office", "issue")
        for name in doc_skills:
            tmpl = (SKILLS / name / "SKILL.md.tmpl").read_text(encoding="utf-8")
            rendered = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("{{MODE_GUARD_DOC}}", tmpl, name)
            self.assertIn("{{COMPLETION_STATUS_DOC}}", tmpl, name)
            self.assertNotIn("{{MODE_GUARD}}", tmpl, name)
            self.assertNotIn("{{CAMPAIGN_CONTEXT}}", tmpl, name)
            if name != "ceo-office":
                self.assertIn("{{CAMPAIGN_CONTEXT_DOC}}", tmpl, name)
            for required in ("DOC_MODE", "批准写代码", "go implement", "开始实现"):
                self.assertIn(required, rendered, f"{name}: missing {required}")
            leaked_scripts = sorted(set(re.findall(r"[a-z_]+\.py", rendered)))
            self.assertEqual(leaked_scripts, [], f"{name} leaked dev scripts: {leaked_scripts}")
            self.assertNotIn("human-decision", rendered, name)
        for dev_doc_skill in ("tech-spec", "issue-split", "review"):
            tmpl = (SKILLS / dev_doc_skill / "SKILL.md.tmpl").read_text(encoding="utf-8")
            self.assertIn("{{MODE_GUARD}}", tmpl, dev_doc_skill)

    def test_workflow_doc_contracts_aligned_status_arch_conformance_and_cli(self):
        implement = (SKILLS / "implement" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        progress_events = (SKILLS / "shared" / "fragments" / "progress-events.md").read_text(encoding="utf-8")
        self.assertNotIn("随后写 `in-progress` 进度事件", implement)
        self.assertNotIn("建 ready MR 并写 `mr-submitted`", implement)
        self.assertIn("不改写票 frontmatter 也不写 `progress.jsonl`", implement)
        self.assertIn("不提供手工写事件 CLI", progress_events)

        arch_ref = (SKILLS / "shared" / "references" / "arch-check.md").read_text(encoding="utf-8")
        contract_ref = (SKILLS / "shared" / "references" / "contract-check.md").read_text(encoding="utf-8")
        closeout_tpl = (SKILLS / "shared" / "templates" / "feature-closeout.md").read_text(encoding="utf-8")
        mr_tpl = (SKILLS / "shared" / "templates" / "mr-description.md").read_text(encoding="utf-8")
        for label, doc in (("arch-check.md", arch_ref), ("contract-check.md", contract_ref),
                           ("feature-closeout.md", closeout_tpl), ("mr-description.md", mr_tpl)):
            self.assertNotIn("禁止手改", doc, label)
            self.assertIn("非阻塞", doc, label)
        self.assertIn("跳过保留", arch_ref)
        self.assertIn("跳过保留", contract_ref)
        self.assertNotIn("ARCHITECTURE.md` 字节检查", mr_tpl)
        self.assertNotIn("票级覆盖矩阵保留在 impl-log", closeout_tpl)

        orca = (SKILLS / "orca" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("verify_issue.py run-candidate", orca)
        self.assertIn("不再另建 `conformance-feature.md`", orca)

        loop = (SKILLS / "shared" / "fragments" / "supervision-loop.md").read_text(encoding="utf-8")
        dev_config = (SKILLS / "shared" / "fragments" / "dev-config.md").read_text(encoding="utf-8")
        self.assertIn("../shared/templates/feature-closeout.md", loop)
        self.assertIn("../shared/templates/mr-description.md", loop)
        self.assertIn("../shared/templates/quarantine-list.yaml", dev_config)
        self.assertIn("../shared/templates/quarantine-list.yaml", implement)

        ai_review = (SKILLS / "ai-review" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("candidate_path", ai_review)
        self.assertIn("`--input`", ai_review)

        issue_split = (SKILLS / "issue-split" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("arch_check.py validate --repo", implement)
        self.assertIn("arch_check.py validate --repo", issue_split)

        how = (SKILLS / "how" / "SKILL.md.tmpl").read_text(encoding="utf-8")
        self.assertIn("不含 Bash 权限", how)
        self.assertIn(".git/HEAD", how)

        generator = (SKILLS / "scripts" / "gen-skill-docs.ts").read_text(encoding="utf-8")
        self.assertIn("ya?ml", generator)
        self.assertIn("shared/references/", generator)
        self.assertIn("referenced local reference not found", generator)

    def test_parallel_test_runner_helpers_and_bytecode_detection(self):
        tests_dir = Path(__file__).resolve().parent
        sys.path.insert(0, str(tests_dir))
        import run_all

        discovered = run_all.discover_test_files(tests_dir, "test_*.py")
        names = [p.name for p in discovered]
        self.assertIn("test_skill_injections.py", names)
        self.assertNotIn("run_all.py", names)
        self.assertEqual(names[0], "test_feature_closeout.py")

        parsed = run_all.parse_unittest_summary(
            "....\n----------------------------------------------------------------------\n"
            "Ran 17 tests in 0.082s\n\nFAILED (failures=2, errors=1, skipped=3)\n"
        )
        self.assertEqual(parsed, {"ran": 17, "failures": 2, "errors": 1, "skipped": 3})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run_all.find_bytecode_artifacts(root), [])
            cache_dir = root / "pkg" / "__pycache__"
            cache_dir.mkdir(parents=True)
            (cache_dir / "x.cpython-311.pyc").write_bytes(b"pyc")
            (root / "loose.pyc").write_bytes(b"pyc")
            artifacts = run_all.find_bytecode_artifacts(root)
            self.assertEqual(len(artifacts), 2)
            self.assertTrue(any(p.endswith("__pycache__") for p in artifacts), artifacts)
            self.assertTrue(any(p.endswith("loose.pyc") for p in artifacts), artifacts)


if __name__ == "__main__":
    unittest.main()

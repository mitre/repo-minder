"""Tests for multi-file campaign support: NOTICE/README/inspec.yml editing.

Covers the generic engine (patch rules, planning, the apply path) plus the
cis-claim-language campaign that is its first consumer. The fixtures under
tests/fixtures/cis/ are real excerpts from the repos that campaign targets, so
these tests exercise the actual text shapes in the fleet rather than idealized
samples.
"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from repo_minder import (  # noqa: E402
    CIS_CLAIM_LANGUAGE_CAMPAIGN as CAMPAIGN,
)
from repo_minder import (  # noqa: E402
    INSPEC_RULES,
    README_RULE_SETS,
    RepoMinder,
    apply_patch_rules,
    load_repo_table,
)

APPROVED_DISCLAIMER = (
    "does not constitute a formal validation of any software system against any CIS Benchmark"
)


@pytest.fixture
def cis_dir():
    return Path(__file__).parent / "fixtures" / "cis"


@pytest.fixture
def minder():
    return RepoMinder(dry_run=True)


@pytest.fixture
def render_vars(minder):
    return minder.build_render_vars(
        "example-cis-baseline",
        {
            "benchmark": "CIS Example Benchmark v1.2.3",
            "benchmark_date": "01-02-2024",
            "baseline_url": "https://github.com/mitre/example-cis-baseline",
        },
    )


FAMILY_FIXTURES = [
    ("a", "readme_family_a.md"),
    ("a", "readme_family_a_overlay_wording.md"),
    ("a_plus", "readme_family_a_plus.md"),
    ("b", "readme_family_b.md"),
    ("overlay_sample", "readme_overlay_sample.md"),
]


class TestReadmeRules:
    """Each README family's anchors must locate and replace the real claim."""

    @pytest.mark.parametrize(("family", "fixture"), FAMILY_FIXTURES)
    def test_claim_is_replaced(self, cis_dir, render_vars, family, fixture):
        original = (cis_dir / fixture).read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, README_RULE_SETS[family], render_vars)

        assert outcome.changed, f"{fixture}: no change produced"
        assert outcome.clean, f"{fixture}: required anchors not found: {outcome.missing}"
        assert APPROVED_DISCLAIMER in outcome.content
        assert "cisecurity.org/cis-securesuite" in outcome.content

    @pytest.mark.parametrize(("family", "fixture"), FAMILY_FIXTURES)
    def test_rules_are_idempotent(self, cis_dir, render_vars, family, fixture):
        """Rerunning must be a no-op -- this is what makes the campaign safe to
        retry after a partial failure."""
        original = (cis_dir / fixture).read_text(encoding="utf-8")
        rules = README_RULE_SETS[family]

        first = apply_patch_rules(original, rules, render_vars)
        second = apply_patch_rules(first.content, rules, render_vars)

        assert not second.changed, f"{fixture}: second pass changed content again"
        assert not second.missing, f"{fixture}: second pass lost anchors: {second.missing}"
        assert second.content == first.content

    @pytest.mark.parametrize(("family", "fixture"), FAMILY_FIXTURES)
    def test_no_validate_claim_survives(self, cis_dir, render_vars, family, fixture):
        """The specific 'validate ... against <benchmark>' assertion must be gone."""
        original = (cis_dir / fixture).read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, README_RULE_SETS[family], render_vars)

        assert not re.search(
            r"[Pp]rofile(?:\s+overlay)?\s+to\s+validate\s+the\s+secure\s+configuration",
            outcome.content,
        )
        assert "when validating compliancy" not in outcome.content

    @pytest.mark.parametrize(("family", "fixture"), FAMILY_FIXTURES)
    def test_following_sections_survive(self, cis_dir, render_vars, family, fixture):
        """A paragraph-level DOTALL match must not swallow the next heading."""
        original = (cis_dir / fixture).read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, README_RULE_SETS[family], render_vars)

        headings_before = re.findall(r"^#{1,6} .*$", original, re.MULTILINE)
        headings_after = re.findall(r"^#{1,6} .*$", outcome.content, re.MULTILINE)
        # Family A+ deliberately retitles one H2; every other heading is kept.
        assert len(headings_after) == len(
            headings_before
        ), f"{fixture}: heading count changed {headings_before} -> {headings_after}"

    def test_family_a_plus_retitles_heading_and_keeps_blank_line(self, cis_dir, render_vars):
        original = (cis_dir / "readme_family_a_plus.md").read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, README_RULE_SETS["a_plus"], render_vars)

        assert "Automated Compliance Validation Profile" not in outcome.content
        assert "## CIS Example Benchmark v1.2.3" in outcome.content
        # Regression guard: \s*$ under MULTILINE used to eat the blank line
        # separating the heading from the paragraph below it.
        assert "## CIS Example Benchmark v1.2.3\n\n" in outcome.content

    def test_family_b_softens_ato_and_dod_claims(self, cis_dir, render_vars):
        original = (cis_dir / "readme_family_b.md").read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, README_RULE_SETS["b"], render_vars)

        assert "will provide information needed to support an" not in outcome.content
        assert "can help inform an Authority to Operate" in outcome.content
        assert "validation to the defined DoD requirements" not in outcome.content

    def test_partially_patched_file_still_gets_remaining_claim_fixed(self, cis_dir, render_vars):
        """If the disclaimer is already present but the old claim is too, the
        rule must still fire -- pattern is checked before applied_pattern."""
        original = (cis_dir / "readme_family_a.md").read_text(encoding="utf-8")
        half_done = original.replace(
            "# aws-foundations-cis-baseline",
            "# aws-foundations-cis-baseline\n\nNote that the execution of this profile "
            + APPROVED_DISCLAIMER
            + ".",
            1,
        )

        outcome = apply_patch_rules(half_done, README_RULE_SETS["a"], render_vars)

        assert "readme_claim" in outcome.applied
        assert not re.search(r"profile to validate the secure configuration", outcome.content)

    def test_missing_anchor_is_reported_not_silently_skipped(self, render_vars):
        outcome = apply_patch_rules(
            "# some-repo\n\nNothing here resembles a CIS claim.\n",
            README_RULE_SETS["a"],
            render_vars,
        )

        assert not outcome.changed
        assert outcome.missing == ["readme_claim"]
        assert not outcome.clean


class TestInspecSummaryRule:
    def test_single_line_summary_replaced(self, cis_dir, render_vars):
        original = (cis_dir / "inspec_single_line.yml").read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, INSPEC_RULES, render_vars)

        assert outcome.clean
        assert "InSpec Validation Profile" not in outcome.content
        assert (
            'summary: "InSpec profile with tests mapped to the '
            'CIS Example Benchmark v1.2.3 - 01-02-2024"' in outcome.content
        )

    def test_folded_multiline_summary_fully_consumed(self, cis_dir, render_vars):
        """A plain YAML scalar can fold across lines. Replacing only the first
        line would leave an orphaned fragment and corrupt the file."""
        original = (cis_dir / "inspec_folded_scalar.yml").read_text(encoding="utf-8")
        assert "\n  Infrastructure Foundations Benchmark" in original, "fixture lost its fold"

        outcome = apply_patch_rules(original, INSPEC_RULES, render_vars)

        assert outcome.clean
        # The folded continuation line must be gone -- not merely the text,
        # which also legitimately appears in this file's `title:` key.
        assert "\n  Infrastructure Foundations Benchmark" not in outcome.content
        assert outcome.content.count("summary:") == 1
        # No orphaned indented fragment may be left behind.
        assert not re.search(r"^summary:.*\n[ \t]+\S", outcome.content, re.MULTILINE)
        # The key that followed the folded summary must still be at column 0.
        assert re.search(r"^description:", outcome.content, re.MULTILINE)

    def test_block_scalar_summary_is_left_alone(self, cis_dir, render_vars):
        """Block scalars (| and >) are excluded by design and must surface as a
        missing anchor rather than being mangled."""
        original = (cis_dir / "inspec_block_scalar.yml").read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, INSPEC_RULES, render_vars)

        assert not outcome.changed
        assert outcome.missing == ["inspec_summary"]
        assert original == outcome.content

    def test_summary_rule_is_idempotent(self, cis_dir, render_vars):
        """The rule re-renders its own output rather than detecting it as
        already-applied (pattern is checked first, by design), so the property
        that matters is that the content is stable across runs."""
        original = (cis_dir / "inspec_single_line.yml").read_text(encoding="utf-8")
        first = apply_patch_rules(original, INSPEC_RULES, render_vars)
        second = apply_patch_rules(first.content, INSPEC_RULES, render_vars)
        third = apply_patch_rules(second.content, INSPEC_RULES, render_vars)

        assert not second.changed
        assert not third.changed
        assert first.content == second.content == third.content

    def test_other_keys_untouched(self, cis_dir, render_vars):
        original = (cis_dir / "inspec_single_line.yml").read_text(encoding="utf-8")
        outcome = apply_patch_rules(original, INSPEC_RULES, render_vars)

        for key in ("name:", "title:", "maintainer:", "license:", "version:"):
            before = re.search(rf"^{key}.*$", original, re.MULTILINE)
            after = re.search(rf"^{key}.*$", outcome.content, re.MULTILINE)
            assert (before is None) == (after is None)
            if before:
                assert before.group(0) == after.group(0), f"{key} was modified"


class TestNoticeTemplates:
    def test_cis_notice_has_required_sections(self, minder):
        notice = minder.campaign_plan_kwargs(CAMPAIGN)["notice_content"]

        assert "# NOTICE" in notice
        assert "## CIS Benchmarks" in notice
        assert "informal, non-authoritative reading" in notice
        assert "sponsorship from, or endorsement of any kind by CIS" in notice
        assert "cisecurity.org/cis-securesuite" in notice
        assert "Case Number 18-3678" in notice
        assert "U.S. Government" in notice

    def test_base_notice_has_no_campaign_section(self, minder):
        notice = minder.notice_base

        assert "# NOTICE" in notice
        assert "CIS Benchmarks" not in notice

    def test_sections_are_blank_line_separated(self, minder):
        """Jinja whitespace control used to glue the AI section onto the
        contact paragraph, producing a run-on NOTICE."""
        for target in ("notice", "license", "both"):
            notice = RepoMinder(
                dry_run=True, ai_assisted=True, ai_disclosure_target=target
            ).campaign_plan_kwargs(CAMPAIGN)["notice_content"]

            assert "\n\n## CIS Benchmarks\n\n" in notice, target
            assert "\n\nFor further information" in notice, target
            if target in ("notice", "both"):
                assert "\n\n## AI-Assisted Development\n\n" in notice, target
                assert "assurance testing.\n\nFor further information" in notice, target
            # No section should ever be triple-spaced.
            assert "\n\n\n" not in notice, target

    def test_notice_paragraphs_are_not_hard_wrapped(self, minder):
        """Deployed NOTICE files use single-line paragraphs (the longest real
        line is ~394 chars). Hard-wrapping the template at a fixed width would
        reflow every paragraph and bury the real change in the diff."""
        notice = minder.campaign_plan_kwargs(CAMPAIGN)["notice_content"]

        for block in notice.split("\n\n"):
            block = block.strip()
            if not block:
                continue
            assert "\n" not in block, f"paragraph is hard-wrapped:\n{block}"

    def test_notice_has_at_least_one_long_line(self, minder):
        """Cheap canary: if someone re-wraps the template, this drops."""
        notice = minder.campaign_plan_kwargs(CAMPAIGN)["notice_content"]

        assert max(len(line) for line in notice.splitlines()) > 200

    def test_notice_ends_with_single_newline(self, minder):
        notice = minder.campaign_plan_kwargs(CAMPAIGN)["notice_content"]

        assert notice.endswith(".\n")
        assert not notice.endswith(".\n\n")

    def test_notice_uses_approved_ai_wording(self, minder):
        """ai-disclaimer.md says 'MITRE employees', so the rendered NOTICE must
        too -- base.j2 renders 'The MITRE Corporation employees' instead."""
        notice = minder.campaign_plan_kwargs(CAMPAIGN)["notice_content"]

        assert "direction and review of MITRE employees" in notice
        assert "The MITRE Corporation employees" not in notice


class TestAIDisclosureRouting:
    def test_default_puts_ai_clause_in_notice_only(self):
        m = RepoMinder(dry_run=True, ai_assisted=True, ai_disclosure_target="notice")

        assert "generative AI" in m.campaign_plan_kwargs(CAMPAIGN)["notice_content"]
        assert "generative AI" not in m.templates["cis"]

    def test_license_target_puts_it_in_license_only(self):
        m = RepoMinder(dry_run=True, ai_assisted=True, ai_disclosure_target="license")

        assert "generative AI" not in m.campaign_plan_kwargs(CAMPAIGN)["notice_content"]
        assert "generative AI" in m.templates["cis"]

    def test_both_target_puts_it_in_both(self):
        m = RepoMinder(dry_run=True, ai_assisted=True, ai_disclosure_target="both")

        assert "generative AI" in m.campaign_plan_kwargs(CAMPAIGN)["notice_content"]
        assert "generative AI" in m.templates["cis"]

    def test_ai_assisted_false_overrides_target(self):
        m = RepoMinder(dry_run=True, ai_assisted=False, ai_disclosure_target="both")

        assert "generative AI" not in m.campaign_plan_kwargs(CAMPAIGN)["notice_content"]
        assert "generative AI" not in m.templates["cis"]

    def test_invalid_target_rejected(self):
        from pydantic import ValidationError

        from repo_minder import Settings

        with pytest.raises(ValidationError):
            Settings(ai_disclosure_target="readme")


class TestCisLicenseTemplate:
    def test_license_cites_creative_commons(self, minder):
        license_text = minder.templates["cis"]

        assert "Creative Commons" in license_text
        assert "Attribution-NonCommercial-ShareAlike 4.0" in license_text
        assert "creativecommons.org/licenses/by-nc-sa/4.0/legalcode" in license_text
        assert "www.cisecurity.org for full terms" in license_text

    def test_license_keeps_its_other_sections(self, minder):
        license_text = minder.templates["cis"]

        for section in (
            "# License",
            "Apache License, Version 2.0",
            "## Redistribution Terms",
            "## Third-Party Content",
            "## Notice",
        ):
            assert section in license_text


class TestBenchmarkTable:
    def test_table_is_valid_json_and_loads(self):
        table = load_repo_table(CAMPAIGN["table"])

        assert "repos" in table
        assert "excluded" in table
        assert table["repos"]

    def test_every_entry_is_well_formed(self):
        table = load_repo_table(CAMPAIGN["table"])
        valid_families = set(README_RULE_SETS) | {None}

        for repo, entry in table["repos"].items():
            assert entry["family"] in valid_families, f"{repo}: bad family {entry['family']!r}"
            assert isinstance(entry["needs_review"], bool), f"{repo}: needs_review not a bool"
            assert entry["benchmark"], f"{repo}: missing benchmark designation"
            assert entry["files"], f"{repo}: no managed files listed"
            assert set(entry["files"]) <= {"license", "notice", "readme", "inspec"}

    def test_repos_needing_a_readme_patch_have_a_family(self):
        table = load_repo_table(CAMPAIGN["table"])

        for repo, entry in table["repos"].items():
            if "readme" in entry["files"]:
                assert entry["family"], f"{repo}: README listed but no family assigned"

    def test_overlay_sample_entry_supplies_baseline_url(self):
        table = load_repo_table(CAMPAIGN["table"])
        for repo, entry in table["repos"].items():
            if entry["family"] == "overlay_sample":
                assert entry.get("baseline_url"), f"{repo}: overlay_sample needs baseline_url"

    def test_excluded_repos_carry_a_reason(self):
        table = load_repo_table(CAMPAIGN["table"])

        for repo, reason in table["excluded"].items():
            assert isinstance(reason, str) and len(reason) > 20, f"{repo}: thin exclusion reason"

    def test_excluded_and_included_are_disjoint(self):
        table = load_repo_table(CAMPAIGN["table"])

        assert not set(table["repos"]) & set(table["excluded"])

    def test_table_file_is_valid_json_on_disk(self):
        """Guards against hand-edits that break the file."""
        json.loads(Path(CAMPAIGN["table"]).read_text(encoding="utf-8"))


class TestPlanCisFileChanges:
    def _plan(self, minder, entry, contents):
        """plan_file_changes() defaults to no campaign, so supply the CIS one."""
        return minder.plan_file_changes(
            "example", entry, contents, **minder.campaign_plan_kwargs(CAMPAIGN)
        )

    def _entry(self, **over):
        entry = {
            "family": "a",
            "benchmark": "CIS Example Benchmark v1.2.3",
            "benchmark_date": "",
            "files": ["license", "notice", "readme", "inspec"],
            "needs_review": False,
        }
        entry.update(over)
        return entry

    def test_absent_notice_is_a_create(self, minder, cis_dir):
        plan = self._plan(minder, self._entry(files=["notice"]), {"notice": None})

        assert plan["notice"]["action"] == "create"
        assert "## CIS Benchmarks" in plan["notice"]["new_content"]

    def test_existing_notice_matching_template_is_unchanged(self, minder):
        current = minder.campaign_plan_kwargs(CAMPAIGN)["notice_content"]
        plan = self._plan(minder, self._entry(files=["notice"]), {"notice": current})

        assert plan["notice"]["action"] == "unchanged"

    def test_divergent_notice_is_an_update(self, minder):
        plan = self._plan(
            minder, self._entry(files=["notice"]), {"notice": "# NOTICE\n\nsomething else\n"}
        )

        assert plan["notice"]["action"] == "update"

    def test_unlisted_file_types_are_not_planned(self, minder):
        plan = self._plan(minder, self._entry(files=["license"]), {"license": "old"})

        assert set(plan) == {"license"}

    def test_missing_readme_is_flagged(self, minder):
        plan = self._plan(minder, self._entry(files=["readme"]), {"readme": None})

        assert plan["readme"]["action"] == "missing_file"
        assert plan["readme"]["problems"]

    def test_null_family_skips_readme_rather_than_erroring(self, minder):
        """cms-ars-5.0-eks-cis-node-overlay has a 'Work in progress' README with
        no claim; it must be skipped, not treated as a failure."""
        plan = self._plan(
            minder,
            self._entry(family=None, files=["readme"]),
            {"readme": "Work in progress (WIP)\n"},
        )

        assert plan["readme"]["action"] == "skip"

    def test_unknown_family_is_an_error(self, minder):
        plan = self._plan(minder, self._entry(family="nope", files=["readme"]), {"readme": "x"})

        assert plan["readme"]["action"] == "error"

    def test_readme_anchor_miss_surfaces_as_problem(self, minder):
        plan = self._plan(
            minder, self._entry(files=["readme"]), {"readme": "# repo\n\nno claim text at all\n"}
        )

        assert plan["readme"]["problems"]
        assert plan["readme"]["action"] == "unchanged"


class TestApplyFileChanges:
    """The write path. Every test here asserts against a fake GitHub surface --
    nothing in this file may touch the network."""

    @pytest.fixture
    def fake(self, monkeypatch):
        """A RepoMinder whose GitHub calls are recorded instead of performed."""
        m = RepoMinder(dry_run=False)
        calls = {"branches": [], "puts": [], "deletes": [], "prs": []}

        monkeypatch.setattr(
            m, "get_repo_metadata", lambda r: {"default_branch": "main", "fork": False}
        )
        monkeypatch.setattr(
            m,
            "create_branch",
            lambda r, b, base: (calls["branches"].append((r, b, base)), True)[1],
        )
        monkeypatch.setattr(
            m,
            "put_file",
            lambda r, p, c, msg, br, sha=None: (
                calls["puts"].append({"path": p, "msg": msg, "branch": br, "sha": sha, "body": c}),
                True,
            )[1],
        )
        monkeypatch.setattr(
            m,
            "delete_file",
            lambda r, p, msg, br: (calls["deletes"].append({"path": p, "branch": br}), True)[1],
        )
        monkeypatch.setattr(
            m,
            "open_pull_request",
            lambda r, head, base, t, b: (
                calls["prs"].append({"head": head, "base": base, "title": t}),
                "https://github.com/mitre/x/pull/1",
            )[1],
        )
        m.managed_paths = {}
        return m, calls

    def _entry(self, **over):
        entry = {
            "family": "a",
            "benchmark": "CIS Example Benchmark v1.2.3",
            "benchmark_date": "",
            "files": ["license", "notice", "readme", "inspec"],
            "needs_review": False,
        }
        entry.update(over)
        return entry

    def _plan(self, **kinds):
        """Build a plan dict directly, so these tests exercise apply only."""
        return {
            kind: {
                "action": action,
                "new_content": f"<{kind} content>",
                "outcome": None,
                "problems": problems or [],
            }
            for kind, (action, problems) in kinds.items()
        }

    def test_happy_path_commits_each_file_and_opens_one_pr(self, fake):
        m, calls = fake
        m.managed_paths = {
            "r:license": ("LICENSE.md", "sha-l"),
            "r:notice": ("NOTICE.md", "sha-n"),
            "r:readme": ("README.md", "sha-r"),
            "r:inspec": ("inspec.yml", "sha-i"),
        }
        plan = self._plan(
            license=("update", None),
            notice=("update", None),
            readme=("update", None),
            inspec=("update", None),
        )

        result = m.apply_file_changes("r", self._entry(), plan, CAMPAIGN)

        assert result["status"] == "success"
        assert result["pr"].endswith("/pull/1")
        assert [p["path"] for p in calls["puts"]] == [
            "LICENSE.md",
            "NOTICE.md",
            "README.md",
            "inspec.yml",
        ]
        # One commit per file, each with its own message, and exactly one PR.
        assert len({p["msg"] for p in calls["puts"]}) == 4
        assert len(calls["prs"]) == 1

    def test_never_writes_to_base_branch(self, fake):
        m, calls = fake
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r", self._entry(files=["readme"]), plan, CAMPAIGN, branch="main"
        )

        assert result["status"] == "refused"
        assert "base branch" in result["refused"][0]
        assert calls["puts"] == []
        assert calls["branches"] == []

    def test_force_cannot_override_base_branch_guard(self, fake):
        m, calls = fake
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r",
            self._entry(files=["readme"]),
            plan,
            CAMPAIGN,
            branch="main",
            force=True,
        )

        assert result["status"] == "refused"
        assert calls["puts"] == []

    def test_refuses_when_an_anchor_was_missing(self, fake):
        m, calls = fake
        plan = self._plan(readme=("unchanged", ["anchor not found: readme_claim"]))

        result = m.apply_file_changes("r", self._entry(files=["readme"]), plan, CAMPAIGN)

        assert result["status"] == "refused"
        assert "anchor not found: readme_claim" in result["refused"]
        assert calls["puts"] == []
        assert calls["branches"] == []

    def test_refuses_when_designation_needs_review(self, fake):
        m, calls = fake
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r", self._entry(files=["readme"], needs_review=True), plan, CAMPAIGN
        )

        assert result["status"] == "refused"
        assert "needs_review" in result["refused"][0]
        assert calls["puts"] == []

    def test_force_overrides_needs_review_and_problems(self, fake):
        m, calls = fake
        m.managed_paths = {"r:readme": ("README.md", "sha-r")}
        plan = self._plan(readme=("update", ["anchor not found: x"]))

        result = m.apply_file_changes(
            "r",
            self._entry(files=["readme"], needs_review=True),
            plan,
            CAMPAIGN,
            force=True,
        )

        assert result["status"] == "success"
        assert [p["path"] for p in calls["puts"]] == ["README.md"]

    def test_nothing_to_do_makes_no_branch(self, fake):
        m, calls = fake
        plan = self._plan(license=("unchanged", None), readme=("unchanged", None))

        result = m.apply_file_changes("r", self._entry(), plan, CAMPAIGN)

        assert result["status"] == "unchanged"
        assert calls["branches"] == []
        assert calls["puts"] == []
        assert calls["prs"] == []

    def test_legacy_license_name_is_normalized_and_old_file_removed(self, fake):
        m, calls = fake
        m.managed_paths = {"r:license": ("LICENSE", "sha-old")}
        plan = self._plan(license=("update", None))

        result = m.apply_file_changes("r", self._entry(files=["license"]), plan, CAMPAIGN)

        assert result["status"] == "success"
        put = calls["puts"][0]
        assert put["path"] == "LICENSE.md"
        # A different path means there is no blob sha to supply.
        assert put["sha"] is None
        assert [d["path"] for d in calls["deletes"]] == ["LICENSE"]

    def test_readme_is_never_renamed(self, fake):
        m, calls = fake
        m.managed_paths = {"r:readme": ("README", "sha-r")}
        plan = self._plan(readme=("update", None))

        m.apply_file_changes("r", self._entry(files=["readme"]), plan, CAMPAIGN)

        assert calls["puts"][0]["path"] == "README"
        assert calls["deletes"] == []

    def test_absent_file_is_created_at_canonical_name(self, fake):
        m, calls = fake
        m.managed_paths = {"r:notice": (None, None)}
        plan = self._plan(notice=("create", None))

        m.apply_file_changes("r", self._entry(files=["notice"]), plan, CAMPAIGN)

        assert calls["puts"][0]["path"] == "NOTICE.md"
        assert calls["puts"][0]["sha"] is None

    def test_all_commits_target_the_feature_branch(self, fake):
        m, calls = fake
        m.managed_paths = {
            "r:license": ("LICENSE.md", "s"),
            "r:readme": ("README.md", "s"),
        }
        plan = self._plan(license=("update", None), readme=("update", None))

        m.apply_file_changes("r", self._entry(files=["license", "readme"]), plan, CAMPAIGN)

        assert {p["branch"] for p in calls["puts"]} == {CAMPAIGN["branch"]}
        assert calls["prs"][0]["base"] == "main"

    def test_open_pr_false_still_commits(self, fake):
        m, calls = fake
        m.managed_paths = {"r:readme": ("README.md", "s")}
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r", self._entry(files=["readme"]), plan, CAMPAIGN, open_pr=False
        )

        assert result["status"] == "success"
        assert calls["puts"]
        assert calls["prs"] == []

    def test_dry_run_reports_dry_run_status(self, monkeypatch):
        m = RepoMinder(dry_run=True)
        monkeypatch.setattr(
            m, "get_repo_metadata", lambda r: {"default_branch": "main", "fork": False}
        )
        # create_branch still reads the base SHA under dry-run, by design, so
        # that a missing base branch is reported rather than discovered later.
        monkeypatch.setattr(
            m, "get_branch_sha", lambda r, b: None if b == CAMPAIGN["branch"] else "basesha"
        )
        m.managed_paths = {"r:readme": ("README.md", "s")}
        plan = {
            "readme": {
                "action": "update",
                "new_content": "x",
                "outcome": None,
                "problems": [],
            }
        }

        result = m.apply_file_changes("r", self._entry(files=["readme"]), plan, CAMPAIGN)

        assert result["status"] == "dry_run"


class TestCampaignDescriptor:
    def test_commit_message_per_managed_file(self):
        assert set(CAMPAIGN["commit_messages"]) == {
            "license",
            "notice",
            "readme",
            "inspec",
        }

    def test_branch_is_not_a_default_branch_name(self):
        assert CAMPAIGN["branch"] not in {"main", "master", "develop"}

    def test_plan_defaults_are_not_cis(self):
        """plan_file_changes must not quietly assume the CIS campaign."""
        import inspect

        sig = inspect.signature(RepoMinder.plan_file_changes)
        assert sig.parameters["license_template"].default == "plain"
        assert sig.parameters["notice_content"].default is None
        assert sig.parameters["readme_rule_sets"].default is None
        assert sig.parameters["inspec_rules"].default is None

    def test_pr_body_discloses_the_wider_license_and_notice_edits(self):
        body = CAMPAIGN["pr_body"]
        assert "copyright year" in body
        assert "boilerplate" in body


class TestCampaignLayout:
    """The word "CIS" means two different things in this repo: a durable
    LICENSE template category, and this one-off campaign. These tests keep the
    two from being confused again."""

    def test_campaign_notice_template_lives_with_the_campaign(self):
        assert (Path(CAMPAIGN["dir"]) / CAMPAIGN["notice_template"]).exists()

    def test_no_campaign_templates_in_the_durable_templates_dir(self):
        """templates/ holds only durable, category-level templates."""
        templates = Path(__file__).parent.parent / "templates"
        assert sorted(p.name for p in templates.glob("*.j2")) == [
            "base.j2",
            "cis.j2",
            "disa.j2",
            "notice.j2",
            "plain.j2",
        ]

    def test_license_template_is_a_durable_category_not_a_campaign_name(self):
        """license_template indexes the pre-existing cis/disa/plain set."""
        m = RepoMinder(dry_run=True)
        assert CAMPAIGN["license_template"] in m.templates
        assert set(m.templates) == {"cis", "disa", "plain"}

    def test_notice_templates_are_keyed_by_campaign_not_by_category(self):
        m = RepoMinder(dry_run=True)
        assert m.notice_templates == {}
        m.campaign_plan_kwargs(CAMPAIGN)
        assert set(m.notice_templates) == {CAMPAIGN["name"]}

    def test_campaign_notice_extends_the_durable_base(self):
        """Proves the prefixed loader resolves the two same-named templates."""
        m = RepoMinder(dry_run=True)
        notice = m.campaign_plan_kwargs(CAMPAIGN)["notice_content"]

        assert "## CIS Benchmarks" in notice  # from the campaign template
        assert "Case Number 18-3678" in notice  # inherited from the base
        assert "CIS" not in m.notice_base  # base stays campaign-agnostic


class TestRunCampaign:
    """The single entry point: plan -> show -> confirm -> apply.

    Every test stubs the GitHub surface; none may touch the network.
    """

    @pytest.fixture
    def stub(self, monkeypatch):
        """Stub RepoMinder's network calls and record apply attempts."""
        import repo_minder

        applied = []

        def fake_fetch(self, repo_name, entry):
            return {kind: f"old {kind}" for kind in entry.get("files", [])}

        def fake_apply(self, repo_name, entry, plan, campaign, **kw):
            applied.append({"repo": repo_name, "kwargs": kw})
            return {
                "repo": repo_name,
                "status": "success",
                "commits": ["README.md"],
                "pr": "https://github.com/mitre/x/pull/1",
                "refused": [],
            }

        monkeypatch.setattr(repo_minder.RepoMinder, "fetch_contents", fake_fetch)
        monkeypatch.setattr(repo_minder.RepoMinder, "apply_file_changes", fake_apply)
        return applied

    def _run(self, **over):
        import repo_minder

        args = {
            "campaign_name": CAMPAIGN["name"],
            "repo": "aws-foundations-cis-baseline",
            "all_repos": False,
            "dry_run": True,
            "show_diff": False,
            "org": None,
            "branch": None,
            "base": None,
            "open_pr": True,
            "override_refusals": False,
            "skip_confirm": False,
        }
        args.update(over)
        return repo_minder.run_campaign(**args)

    def test_dry_run_writes_nothing(self, stub):
        code = self._run(dry_run=True)

        assert code == 0
        assert stub == [], "dry run must not reach apply_file_changes"

    def test_non_interactive_without_force_refuses_to_write(self, stub, monkeypatch):
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)

        code = self._run(dry_run=False)

        assert code == 1
        assert stub == [], "must not write without confirmation"

    def test_declining_the_prompt_writes_nothing(self, stub, monkeypatch):
        import repo_minder

        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(repo_minder.typer, "confirm", lambda *a, **k: False)

        code = self._run(dry_run=False)

        assert code == 1
        assert stub == [], "answering no must not write"

    def test_accepting_the_prompt_applies(self, stub, monkeypatch):
        import repo_minder

        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(repo_minder.typer, "confirm", lambda *a, **k: True)

        code = self._run(dry_run=False)

        assert code == 0
        assert [a["repo"] for a in stub] == ["aws-foundations-cis-baseline"]

    def test_force_skips_the_prompt(self, stub, monkeypatch):
        import repo_minder

        def boom(*a, **k):
            raise AssertionError("confirm must not be called when skip_confirm is set")

        monkeypatch.setattr(repo_minder.typer, "confirm", boom)

        code = self._run(dry_run=False, skip_confirm=True)

        assert code == 0
        assert len(stub) == 1

    def test_override_refusals_is_passed_through_separately_from_confirm(self, stub, monkeypatch):
        """--force (skip prompt) must not imply --override-refusals (skip gates)."""
        code = self._run(dry_run=False, skip_confirm=True, override_refusals=False)

        assert code == 0
        assert stub[0]["kwargs"]["force"] is False

    def test_override_refusals_reaches_apply_when_requested(self, stub):
        self._run(dry_run=False, skip_confirm=True, override_refusals=True)

        assert stub[0]["kwargs"]["force"] is True

    def test_unknown_campaign_is_an_error(self, stub):
        assert self._run(campaign_name="nope") == 1
        assert stub == []

    def test_campaign_needs_a_target(self, stub):
        assert self._run(repo=None, all_repos=False) == 1
        assert stub == []

    def test_repo_outside_the_table_is_an_error(self, stub):
        assert self._run(repo="not-a-real-repo") == 1
        assert stub == []

    def test_excluded_repo_is_rejected_with_its_reason(self, stub, capsys):
        table = load_repo_table(CAMPAIGN["table"])
        excluded = next(iter(table["excluded"]))

        assert self._run(repo=excluded) == 1
        assert stub == []

    def test_all_repos_plans_the_whole_table(self, stub):
        table = load_repo_table(CAMPAIGN["table"])

        code = self._run(repo=None, all_repos=True, dry_run=True)

        assert code == 0
        assert stub == []
        # Sanity: the table is the fleet, not a single repo.
        assert len(table["repos"]) > 1

    def test_branch_and_base_are_forwarded(self, stub, monkeypatch):
        self._run(
            dry_run=False,
            skip_confirm=True,
            branch="custom/branch",
            base="develop",
            open_pr=False,
        )

        kw = stub[0]["kwargs"]
        assert kw["branch"] == "custom/branch"
        assert kw["base_branch"] == "develop"
        assert kw["open_pr"] is False

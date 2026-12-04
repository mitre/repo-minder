"""Tests for multi-file campaign support: the engine, loader and apply path.

These run against a synthetic campaign under tests/fixtures/campaigns/example.
Real campaigns are data and live outside this repository, so nothing here
depends on any particular organisation's text or repo list.
"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from repo_minder import (  # noqa: E402
    PARA_END,
    RepoMinder,
    apply_patch_rules,
    load_campaign,
    load_repo_table,
    resolve_campaign,
)

EXAMPLE_DIR = Path(__file__).parent / "fixtures" / "campaigns" / "example"
SAMPLES = EXAMPLE_DIR / "samples"


@pytest.fixture
def campaign():
    return load_campaign(EXAMPLE_DIR)


@pytest.fixture
def minder():
    return RepoMinder(dry_run=True)


@pytest.fixture
def kwargs(minder, campaign):
    return minder.campaign_plan_kwargs(campaign)


@pytest.fixture
def render_vars(minder, campaign):
    return minder.build_render_vars(
        "widget-simple-baseline",
        {"benchmark": "Widget Benchmark v1.2.3", "benchmark_date": "01-02-2024"},
        campaign["vars"],
    )


def sample(name):
    return (SAMPLES / name).read_text(encoding="utf-8")


class TestCampaignLoader:
    """A campaign is data, so malformed data must fail loudly at load time."""

    def test_loads_rules_and_resolves_paths(self, campaign):
        assert campaign["name"] == "example-campaign"
        assert campaign["dir"] == EXAMPLE_DIR
        assert campaign["table"] == EXAMPLE_DIR / "repos.json"
        assert sorted(campaign["readme_rule_sets"]) == ["simple", "with_heading"]
        assert [r.name for r in campaign["inspec_rules"]] == ["inspec_summary"]

    def test_para_end_macro_is_expanded(self, campaign):
        """Campaigns write {PARA_END} rather than hand-copying the regex."""
        pattern = campaign["readme_rule_sets"]["simple"][0].pattern

        assert "{PARA_END}" not in pattern
        assert PARA_END in pattern

    def test_flags_are_parsed_from_names(self, campaign):
        rule = campaign["readme_rule_sets"]["simple"][0]

        assert rule.flags & re.MULTILINE
        assert rule.flags & re.DOTALL

    def test_optional_rule_round_trips(self, campaign):
        optional = [r for r in campaign["readme_rule_sets"]["with_heading"] if not r.required]

        assert [r.name for r in optional] == ["readme_optional_note"]

    def test_unknown_flag_is_rejected(self, tmp_path):
        self._write_campaign(tmp_path, flags=["MULTILINE", "NOT_A_FLAG"])

        with pytest.raises(ValueError, match="unknown regex flag"):
            load_campaign(tmp_path)

    def test_invalid_regex_is_rejected(self, tmp_path):
        self._write_campaign(tmp_path, pattern="^unbalanced(")

        with pytest.raises(ValueError, match="invalid pattern"):
            load_campaign(tmp_path)

    def test_rule_missing_required_key_is_rejected(self, tmp_path):
        self._write_campaign(tmp_path, drop="replacement")

        with pytest.raises(ValueError, match="missing required key"):
            load_campaign(tmp_path)

    def test_campaign_missing_required_key_is_rejected(self, tmp_path):
        self._write_campaign(tmp_path, drop_campaign="branch")

        with pytest.raises(ValueError, match="missing required key 'branch'"):
            load_campaign(tmp_path)

    def test_absent_manifest_is_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="No campaign manifest"):
            load_campaign(tmp_path)

    def test_inline_repo_table_is_supported(self, tmp_path):
        self._write_campaign(tmp_path, repos={"repos": {}, "excluded": {}})
        loaded = load_campaign(tmp_path)

        assert loaded["table"] is None
        assert loaded["repo_table"] == {"repos": {}, "excluded": {}}

    def test_non_object_repos_is_rejected(self, tmp_path):
        self._write_campaign(tmp_path, repos=42)

        with pytest.raises(ValueError, match="must be a filename or an inline object"):
            load_campaign(tmp_path)

    def test_resolve_accepts_a_path(self):
        assert resolve_campaign(str(EXAMPLE_DIR))["name"] == "example-campaign"

    def test_resolve_accepts_a_name_under_a_campaigns_dir(self):
        resolved = resolve_campaign("example", EXAMPLE_DIR.parent)

        assert resolved["name"] == "example-campaign"

    def test_resolve_reports_where_it_looked(self):
        with pytest.raises(ValueError, match="not found"):
            resolve_campaign("no-such-campaign", EXAMPLE_DIR.parent)

    @staticmethod
    def _write_campaign(
        tmp_path, flags=None, pattern=None, drop=None, drop_campaign=None, repos=None
    ):
        rule = {
            "name": "r",
            "pattern": pattern or "^claim{PARA_END}",
            "replacement": "new",
            "flags": flags if flags is not None else ["MULTILINE"],
        }
        if drop:
            rule.pop(drop)
        manifest = {
            "name": "t",
            "repos": repos if repos is not None else {"repos": {}, "excluded": {}},
            "notice_template": "notice.j2",
            "branch": "chore/t",
            "commit_messages": {},
            "readme_rule_sets": {"only": [rule]},
        }
        if drop_campaign:
            manifest.pop(drop_campaign)
        (tmp_path / "campaign.json").write_text(json.dumps(manifest), encoding="utf-8")


class TestReadmeRules:
    @pytest.mark.parametrize(
        ("family", "fixture"),
        [("simple", "readme_simple.md"), ("with_heading", "readme_with_heading.md")],
    )
    def test_claim_is_replaced(self, campaign, render_vars, family, fixture):
        outcome = apply_patch_rules(
            sample(fixture), campaign["readme_rule_sets"][family], render_vars
        )

        assert outcome.changed
        assert outcome.clean, f"anchors not found: {outcome.missing}"
        assert "Running it is not a formal assessment" in outcome.content
        assert "that verifies the secure configuration" not in outcome.content

    @pytest.mark.parametrize(
        ("family", "fixture"),
        [("simple", "readme_simple.md"), ("with_heading", "readme_with_heading.md")],
    )
    def test_rules_are_idempotent(self, campaign, render_vars, family, fixture):
        """Rerunning must be a no-op, so a partially-failed run is safe to retry."""
        rules = campaign["readme_rule_sets"][family]

        first = apply_patch_rules(sample(fixture), rules, render_vars)
        second = apply_patch_rules(first.content, rules, render_vars)

        assert not second.changed
        assert not second.missing
        assert first.content == second.content

    @pytest.mark.parametrize(
        ("family", "fixture"),
        [("simple", "readme_simple.md"), ("with_heading", "readme_with_heading.md")],
    )
    def test_following_sections_survive(self, campaign, render_vars, family, fixture):
        """A DOTALL paragraph match must not swallow the next heading."""
        original = sample(fixture)
        outcome = apply_patch_rules(original, campaign["readme_rule_sets"][family], render_vars)

        before = re.findall(r"^#{1,6} .*$", original, re.MULTILINE)
        after = re.findall(r"^#{1,6} .*$", outcome.content, re.MULTILINE)
        assert len(after) == len(before), f"heading count changed: {before} -> {after}"
        assert "## Requirements" in outcome.content or "## Getting Started" in outcome.content

    def test_multi_line_paragraph_is_fully_replaced(self, campaign, render_vars):
        """The claim in this fixture spans three lines."""
        outcome = apply_patch_rules(
            sample("readme_with_heading.md"),
            campaign["readme_rule_sets"]["with_heading"],
            render_vars,
        )

        assert "across several" not in outcome.content
        assert "lines of prose" not in outcome.content

    def test_heading_retitle_keeps_the_blank_line(self, campaign, render_vars):
        """Regression: \\s*$ under MULTILINE ate the blank line after a heading."""
        outcome = apply_patch_rules(
            sample("readme_with_heading.md"),
            campaign["readme_rule_sets"]["with_heading"],
            render_vars,
        )

        assert "Automated Verification Profile" not in outcome.content
        assert "## Widget Benchmark v1.2.3\n\n" in outcome.content

    def test_optional_rule_absent_is_not_a_failure(self, campaign, render_vars):
        """This fixture has the heading and the claim, but no 'guarantees'
        sentence, so only the optional rule finds nothing."""
        outcome = apply_patch_rules(
            sample("readme_with_heading_no_note.md"),
            campaign["readme_rule_sets"]["with_heading"],
            render_vars,
        )

        assert outcome.clean, outcome.missing
        assert outcome.optional_missing == ["readme_optional_note"]

    def test_absent_required_rule_is_still_a_failure(self, campaign, render_vars):
        """Contrast with the above: readme_simple.md lacks the heading, which
        is a required rule, so the outcome is not clean."""
        outcome = apply_patch_rules(
            sample("readme_simple.md"),
            campaign["readme_rule_sets"]["with_heading"],
            render_vars,
        )

        assert not outcome.clean
        assert outcome.missing == ["readme_heading"]
        assert "readme_optional_note" in outcome.optional_missing

    def test_missing_required_anchor_is_reported(self, campaign, render_vars):
        outcome = apply_patch_rules(
            sample("readme_no_claim.md"),
            campaign["readme_rule_sets"]["simple"],
            render_vars,
        )

        assert not outcome.changed
        assert outcome.missing == ["readme_claim"]
        assert not outcome.clean

    def test_partially_patched_file_still_gets_the_remaining_claim(self, campaign, render_vars):
        """pattern is checked before applied_pattern, so a half-done file is fixed."""
        half = sample("readme_simple.md").replace(
            "# widget-simple-baseline",
            "# widget-simple-baseline\n\nRunning it is not a formal assessment.",
            1,
        )

        outcome = apply_patch_rules(half, campaign["readme_rule_sets"]["simple"], render_vars)

        assert "readme_claim" in outcome.applied
        assert "that verifies the secure configuration" not in outcome.content

    def test_campaign_vars_reach_the_replacement(self, campaign, render_vars):
        outcome = apply_patch_rules(
            sample("readme_simple.md"),
            campaign["readme_rule_sets"]["simple"],
            render_vars,
        )

        assert "https://example.test/docs" in outcome.content
        assert "https://example.test/product" in outcome.content


class TestInspecSummaryRule:
    def test_single_line_summary_replaced(self, campaign, render_vars):
        outcome = apply_patch_rules(
            sample("inspec_single_line.yml"), campaign["inspec_rules"], render_vars
        )

        assert outcome.clean
        assert "Widget Verification Profile" not in outcome.content
        assert (
            'summary: "Widget profile with tests mapped to the '
            'Widget Benchmark v1.2.3 - 01-02-2024"' in outcome.content
        )

    def test_folded_multiline_summary_fully_consumed(self, campaign, render_vars):
        """A plain YAML scalar can fold across lines. Replacing only the first
        line would leave an orphaned fragment and corrupt the file."""
        original = sample("inspec_folded_scalar.yml")
        assert "\n  spanning two folded lines" in original, "fixture lost its fold"

        outcome = apply_patch_rules(original, campaign["inspec_rules"], render_vars)

        assert outcome.clean
        assert "spanning two folded lines" not in outcome.content
        assert outcome.content.count("summary:") == 1
        assert not re.search(r"^summary:.*\n[ \t]+\S", outcome.content, re.MULTILINE)
        assert re.search(r"^description:", outcome.content, re.MULTILINE)

    def test_block_scalar_summary_is_left_alone(self, campaign, render_vars):
        """Block scalars are excluded by design and must surface as a missing
        anchor rather than being mangled."""
        original = sample("inspec_block_scalar.yml")
        outcome = apply_patch_rules(original, campaign["inspec_rules"], render_vars)

        assert not outcome.changed
        assert outcome.missing == ["inspec_summary"]
        assert outcome.content == original

    def test_summary_rule_is_stable_across_runs(self, campaign, render_vars):
        first = apply_patch_rules(
            sample("inspec_single_line.yml"), campaign["inspec_rules"], render_vars
        )
        second = apply_patch_rules(first.content, campaign["inspec_rules"], render_vars)
        third = apply_patch_rules(second.content, campaign["inspec_rules"], render_vars)

        assert first.content == second.content == third.content

    def test_other_keys_untouched(self, campaign, render_vars):
        original = sample("inspec_single_line.yml")
        outcome = apply_patch_rules(original, campaign["inspec_rules"], render_vars)

        for key in ("name:", "title:", "maintainer:", "license:", "version:"):
            before = re.search(rf"^{key}.*$", original, re.MULTILINE)
            after = re.search(rf"^{key}.*$", outcome.content, re.MULTILINE)
            assert before.group(0) == after.group(0), f"{key} was modified"


class TestNoticeRendering:
    def test_campaign_notice_extends_the_durable_base(self, minder, kwargs):
        notice = kwargs["notice_content"]

        assert "## Widget Benchmarks" in notice  # from the campaign template
        assert "Case Number 18-3678" in notice  # inherited from templates/notice.j2
        assert "# NOTICE" in notice

    def test_campaign_vars_render_in_the_notice(self, kwargs):
        assert "https://example.test/product" in kwargs["notice_content"]

    def test_durable_base_notice_knows_nothing_of_the_campaign(self, minder):
        assert "Widget" not in minder.notice_base

    def test_notice_paragraphs_are_not_hard_wrapped(self, kwargs):
        """Deployed NOTICE files use single-line paragraphs; wrapping the
        template would reflow every paragraph and bury the real change."""
        for block in kwargs["notice_content"].split("\n\n"):
            block = block.strip()
            if block:
                assert "\n" not in block, f"paragraph is hard-wrapped:\n{block}"

    def test_notice_ends_with_a_single_newline(self, kwargs):
        assert kwargs["notice_content"].endswith(".\n")
        assert not kwargs["notice_content"].endswith("\n\n")

    def test_notice_templates_are_keyed_by_campaign(self, minder, campaign):
        assert minder.notice_templates == {}
        minder.campaign_plan_kwargs(campaign)
        assert set(minder.notice_templates) == {"example-campaign"}


class TestAIDisclosureRouting:
    def _notice(self, target, campaign):
        m = RepoMinder(dry_run=True, ai_assisted=True, ai_disclosure_target=target)
        return m, m.campaign_plan_kwargs(campaign)["notice_content"]

    def test_default_puts_the_clause_in_notice_only(self, campaign):
        m, notice = self._notice("notice", campaign)

        assert "generative AI" in notice
        assert "generative AI" not in m.templates["plain"]

    def test_license_target_puts_it_in_license_only(self, campaign):
        m, notice = self._notice("license", campaign)

        assert "generative AI" not in notice
        assert "generative AI" in m.templates["plain"]

    def test_both_target_puts_it_in_both(self, campaign):
        m, notice = self._notice("both", campaign)

        assert "generative AI" in notice
        assert "generative AI" in m.templates["plain"]

    def test_ai_assisted_false_overrides_the_target(self, campaign):
        m = RepoMinder(dry_run=True, ai_assisted=False, ai_disclosure_target="both")
        notice = m.campaign_plan_kwargs(campaign)["notice_content"]

        assert "generative AI" not in notice
        assert "generative AI" not in m.templates["plain"]

    def test_invalid_target_is_rejected(self):
        from pydantic import ValidationError

        from repo_minder import Settings

        with pytest.raises(ValidationError):
            Settings(ai_disclosure_target="readme")


class TestRepoTable:
    def test_table_loads(self, campaign):
        table = load_repo_table(campaign["table"])

        assert "repos" in table and "excluded" in table

    def test_entries_are_well_formed(self, campaign):
        table = load_repo_table(campaign["table"])
        valid = set(campaign["readme_rule_sets"]) | {None}

        for repo, entry in table["repos"].items():
            assert entry["family"] in valid, f"{repo}: bad family"
            assert isinstance(entry["needs_review"], bool)
            assert entry["benchmark"]
            assert set(entry["files"]) <= {"license", "notice", "readme", "inspec"}

    def test_repos_needing_a_readme_patch_have_a_family(self, campaign):
        table = load_repo_table(campaign["table"])

        for repo, entry in table["repos"].items():
            if "readme" in entry["files"]:
                assert entry["family"], f"{repo}: README listed but no family"

    def test_excluded_and_included_are_disjoint(self, campaign):
        table = load_repo_table(campaign["table"])

        assert not set(table["repos"]) & set(table["excluded"])


class TestPlanFileChanges:
    def _entry(self, **over):
        entry = {
            "family": "simple",
            "benchmark": "Widget Benchmark v1.2.3",
            "benchmark_date": "",
            "files": ["license", "notice", "readme", "inspec"],
            "needs_review": False,
        }
        entry.update(over)
        return entry

    def _plan(self, minder, kwargs, entry, contents):
        return minder.plan_file_changes("widget", entry, contents, **kwargs)

    def test_absent_notice_is_a_create(self, minder, kwargs):
        plan = self._plan(minder, kwargs, self._entry(files=["notice"]), {"notice": None})

        assert plan["notice"]["action"] == "create"
        assert "## Widget Benchmarks" in plan["notice"]["new_content"]

    def test_matching_notice_is_unchanged(self, minder, kwargs):
        plan = self._plan(
            minder, kwargs, self._entry(files=["notice"]), {"notice": kwargs["notice_content"]}
        )

        assert plan["notice"]["action"] == "unchanged"

    def test_divergent_notice_is_an_update(self, minder, kwargs):
        plan = self._plan(
            minder, kwargs, self._entry(files=["notice"]), {"notice": "# NOTICE\n\nother\n"}
        )

        assert plan["notice"]["action"] == "update"

    def test_unlisted_file_types_are_not_planned(self, minder, kwargs):
        plan = self._plan(minder, kwargs, self._entry(files=["license"]), {"license": "old"})

        assert set(plan) == {"license"}

    def test_missing_readme_is_flagged(self, minder, kwargs):
        plan = self._plan(minder, kwargs, self._entry(files=["readme"]), {"readme": None})

        assert plan["readme"]["action"] == "missing_file"
        assert plan["readme"]["problems"]

    def test_null_family_skips_readme(self, minder, kwargs):
        plan = self._plan(
            minder,
            kwargs,
            self._entry(family=None, files=["readme"]),
            {"readme": "Work in progress\n"},
        )

        assert plan["readme"]["action"] == "skip"

    def test_unknown_family_is_an_error(self, minder, kwargs):
        plan = self._plan(
            minder, kwargs, self._entry(family="nope", files=["readme"]), {"readme": "x"}
        )

        assert plan["readme"]["action"] == "error"

    def test_anchor_miss_surfaces_as_a_problem(self, minder, kwargs):
        plan = self._plan(
            minder,
            kwargs,
            self._entry(files=["readme"]),
            {"readme": sample("readme_no_claim.md")},
        )

        assert plan["readme"]["problems"]
        assert plan["readme"]["action"] == "unchanged"

    def test_plan_defaults_are_campaign_agnostic(self):
        """plan_file_changes must not assume any particular campaign."""
        import inspect

        sig = inspect.signature(RepoMinder.plan_file_changes)

        assert sig.parameters["license_template"].default == "plain"
        assert sig.parameters["notice_content"].default is None
        assert sig.parameters["readme_rule_sets"].default is None
        assert sig.parameters["inspec_rules"].default is None
        assert sig.parameters["extra_vars"].default is None

    def test_whole_fleet_is_idempotent(self, minder, kwargs, campaign):
        """Feed every planned result back in; a second pass must change nothing."""
        table = load_repo_table(campaign["table"])
        name_map = {
            "license": None,
            "notice": None,
            "readme": "readme_simple.md",
            "inspec": "inspec_single_line.yml",
        }

        for repo, entry in table["repos"].items():
            contents = {}
            for kind in entry["files"]:
                fixture = name_map[kind]
                contents[kind] = sample(fixture) if fixture else f"stale {kind}\n"
            if entry["family"] == "with_heading":
                contents["readme"] = sample("readme_with_heading.md")

            first = minder.plan_file_changes(repo, entry, contents, **kwargs)
            second_contents = dict(contents)
            for kind, info in first.items():
                if info["action"] in ("create", "update") and info["new_content"]:
                    second_contents[kind] = info["new_content"]
            second = minder.plan_file_changes(repo, entry, second_contents, **kwargs)

            for kind, info in second.items():
                assert info["action"] in (
                    "unchanged",
                    "skip",
                    "missing_file",
                ), f"{repo}[{kind}] second pass = {info['action']}"


class TestApplyFileChanges:
    """The write path. Every GitHub call is stubbed; nothing touches the network."""

    @pytest.fixture
    def fake(self, monkeypatch):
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
                calls["puts"].append({"path": p, "msg": msg, "branch": br, "sha": sha}),
                True,
            )[1],
        )
        monkeypatch.setattr(
            m,
            "delete_file",
            lambda r, p, msg, br: (calls["deletes"].append({"path": p}), True)[1],
        )
        monkeypatch.setattr(
            m,
            "open_pull_request",
            lambda r, head, base, t, b: (
                calls["prs"].append({"head": head, "base": base}),
                "https://example.test/pull/1",
            )[1],
        )
        m.managed_paths = {}
        return m, calls

    def _entry(self, **over):
        entry = {
            "family": "simple",
            "benchmark": "Widget Benchmark v1.2.3",
            "files": ["license", "notice", "readme", "inspec"],
            "needs_review": False,
        }
        entry.update(over)
        return entry

    def _plan(self, **kinds):
        return {
            kind: {
                "action": action,
                "new_content": f"<{kind}>",
                "outcome": None,
                "problems": problems or [],
            }
            for kind, (action, problems) in kinds.items()
        }

    def test_happy_path_commits_each_file_and_opens_one_pr(self, fake, campaign):
        m, calls = fake
        m.managed_paths = {
            "r:license": ("LICENSE.md", "s"),
            "r:notice": ("NOTICE.md", "s"),
            "r:readme": ("README.md", "s"),
            "r:inspec": ("inspec.yml", "s"),
        }
        plan = self._plan(
            license=("update", None),
            notice=("update", None),
            readme=("update", None),
            inspec=("update", None),
        )

        result = m.apply_file_changes("r", self._entry(), plan, campaign)

        assert result["status"] == "success"
        assert [p["path"] for p in calls["puts"]] == [
            "LICENSE.md",
            "NOTICE.md",
            "README.md",
            "inspec.yml",
        ]
        assert len({p["msg"] for p in calls["puts"]}) == 4
        assert len(calls["prs"]) == 1

    def test_never_writes_to_the_base_branch(self, fake, campaign):
        m, calls = fake
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r", self._entry(files=["readme"]), plan, campaign, branch="main"
        )

        assert result["status"] == "refused"
        assert "base branch" in result["refused"][0]
        assert calls["puts"] == []
        assert calls["branches"] == []

    def test_force_cannot_override_the_base_branch_guard(self, fake, campaign):
        m, calls = fake
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r", self._entry(files=["readme"]), plan, campaign, branch="main", force=True
        )

        assert result["status"] == "refused"
        assert calls["puts"] == []

    def test_refuses_when_an_anchor_was_missing(self, fake, campaign):
        m, calls = fake
        plan = self._plan(readme=("unchanged", ["anchor not found: readme_claim"]))

        result = m.apply_file_changes("r", self._entry(files=["readme"]), plan, campaign)

        assert result["status"] == "refused"
        assert calls["puts"] == []
        assert calls["branches"] == []

    def test_refuses_when_the_entry_needs_review(self, fake, campaign):
        m, calls = fake
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r", self._entry(files=["readme"], needs_review=True), plan, campaign
        )

        assert result["status"] == "refused"
        assert "needs_review" in result["refused"][0]
        assert calls["puts"] == []

    def test_force_overrides_review_and_anchor_gates(self, fake, campaign):
        m, calls = fake
        m.managed_paths = {"r:readme": ("README.md", "s")}
        plan = self._plan(readme=("update", ["anchor not found: x"]))

        result = m.apply_file_changes(
            "r",
            self._entry(files=["readme"], needs_review=True),
            plan,
            campaign,
            force=True,
        )

        assert result["status"] == "success"
        assert [p["path"] for p in calls["puts"]] == ["README.md"]

    def test_nothing_to_do_makes_no_branch(self, fake, campaign):
        m, calls = fake
        plan = self._plan(license=("unchanged", None), readme=("unchanged", None))

        result = m.apply_file_changes("r", self._entry(), plan, campaign)

        assert result["status"] == "unchanged"
        assert calls["branches"] == []
        assert calls["puts"] == []

    def test_legacy_license_name_is_normalised_and_old_file_removed(self, fake, campaign):
        m, calls = fake
        m.managed_paths = {"r:license": ("LICENSE", "sha-old")}
        plan = self._plan(license=("update", None))

        m.apply_file_changes("r", self._entry(files=["license"]), plan, campaign)

        assert calls["puts"][0]["path"] == "LICENSE.md"
        assert calls["puts"][0]["sha"] is None  # different path, no blob sha
        assert [d["path"] for d in calls["deletes"]] == ["LICENSE"]

    def test_readme_is_never_renamed(self, fake, campaign):
        m, calls = fake
        m.managed_paths = {"r:readme": ("README", "s")}
        plan = self._plan(readme=("update", None))

        m.apply_file_changes("r", self._entry(files=["readme"]), plan, campaign)

        assert calls["puts"][0]["path"] == "README"
        assert calls["deletes"] == []

    def test_all_commits_target_the_campaign_branch(self, fake, campaign):
        m, calls = fake
        m.managed_paths = {"r:readme": ("README.md", "s")}
        plan = self._plan(readme=("update", None))

        m.apply_file_changes("r", self._entry(files=["readme"]), plan, campaign)

        assert {p["branch"] for p in calls["puts"]} == {campaign["branch"]}
        assert calls["prs"][0]["base"] == "main"

    def test_open_pr_false_still_commits(self, fake, campaign):
        m, calls = fake
        m.managed_paths = {"r:readme": ("README.md", "s")}
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes(
            "r", self._entry(files=["readme"]), plan, campaign, open_pr=False
        )

        assert result["status"] == "success"
        assert calls["puts"]
        assert calls["prs"] == []

    def test_dry_run_reports_dry_run(self, monkeypatch, campaign):
        m = RepoMinder(dry_run=True)
        monkeypatch.setattr(
            m, "get_repo_metadata", lambda r: {"default_branch": "main", "fork": False}
        )
        monkeypatch.setattr(
            m,
            "get_branch_sha",
            lambda r, b: None if b == campaign["branch"] else "basesha",
        )
        m.managed_paths = {"r:readme": ("README.md", "s")}
        plan = self._plan(readme=("update", None))

        result = m.apply_file_changes("r", self._entry(files=["readme"]), plan, campaign)

        assert result["status"] == "dry_run"


class TestRunCampaign:
    """plan -> show -> confirm -> apply, driven through the single entry point."""

    @pytest.fixture
    def stub(self, monkeypatch):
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
                "pr": "https://example.test/pull/1",
                "refused": [],
            }

        monkeypatch.setattr(repo_minder.RepoMinder, "fetch_contents", fake_fetch)
        monkeypatch.setattr(repo_minder.RepoMinder, "apply_file_changes", fake_apply)
        return applied

    def _run(self, **over):
        import repo_minder

        args = {
            "campaign_name": str(EXAMPLE_DIR),
            "repo": "widget-simple-baseline",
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
        assert self._run(dry_run=True) == 0
        assert stub == []

    def test_non_interactive_without_force_refuses(self, stub, monkeypatch):
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)

        assert self._run(dry_run=False) == 1
        assert stub == []

    def test_declining_the_prompt_writes_nothing(self, stub, monkeypatch):
        import repo_minder

        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(repo_minder.typer, "confirm", lambda *a, **k: False)

        assert self._run(dry_run=False) == 1
        assert stub == []

    def test_accepting_the_prompt_applies(self, stub, monkeypatch):
        import repo_minder

        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(repo_minder.typer, "confirm", lambda *a, **k: True)

        assert self._run(dry_run=False) == 0
        assert [a["repo"] for a in stub] == ["widget-simple-baseline"]

    def test_force_skips_the_prompt(self, stub, monkeypatch):
        import repo_minder

        def boom(*a, **k):
            raise AssertionError("confirm must not be called when skip_confirm is set")

        monkeypatch.setattr(repo_minder.typer, "confirm", boom)

        assert self._run(dry_run=False, skip_confirm=True) == 0
        assert len(stub) == 1

    def test_prompt_skip_does_not_imply_gate_override(self, stub):
        """--force must not quietly disable the refusal gates."""
        self._run(dry_run=False, skip_confirm=True, override_refusals=False)

        assert stub[0]["kwargs"]["force"] is False

    def test_override_refusals_reaches_apply(self, stub):
        self._run(dry_run=False, skip_confirm=True, override_refusals=True)

        assert stub[0]["kwargs"]["force"] is True

    def test_unknown_campaign_is_an_error(self, stub):
        assert self._run(campaign_name="definitely-not-a-campaign") == 1
        assert stub == []

    def test_campaign_needs_a_target(self, stub):
        assert self._run(repo=None, all_repos=False) == 1
        assert stub == []

    def test_repo_outside_the_table_is_an_error(self, stub):
        assert self._run(repo="not-in-the-table") == 1
        assert stub == []

    def test_excluded_repo_is_rejected(self, stub):
        assert self._run(repo="widget-unrelated-repo") == 1
        assert stub == []

    def test_branch_base_and_pr_flags_are_forwarded(self, stub):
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


class TestToolCarriesNoCampaignData:
    """The tool must stay reusable: no organisation's text or repo list here."""

    def test_no_campaign_directory_is_committed(self):
        """Real campaigns live outside the repo and are gitignored."""
        gitignore = (Path(__file__).parent.parent / ".gitignore").read_text()

        assert "/campaigns/" in gitignore

    def test_templates_dir_holds_only_durable_categories(self):
        templates = Path(__file__).parent.parent / "templates"

        assert sorted(p.name for p in templates.glob("*.j2")) == [
            "base.j2",
            "cis.j2",
            "disa.j2",
            "notice.j2",
            "plain.j2",
        ]

    def test_no_patch_rules_are_defined_in_the_tool(self):
        """Rules are campaign data, loaded from a manifest, not hardcoded."""
        import repo_minder

        for attr in dir(repo_minder):
            if attr.endswith(("_RULES", "_RULE_SETS")):
                pytest.fail(f"repo_minder defines rule data: {attr}")

    def test_settings_carry_no_campaign_specific_values(self):
        from repo_minder import Settings

        for field in Settings.model_fields:
            assert "cis" not in field, f"campaign-specific setting: {field}"
            assert "securesuite" not in field.lower()

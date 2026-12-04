#!/usr/bin/env python3
"""Standardize LICENSE files across MITRE SAF team repositories.

This script:
1. Gets all repos from MITRE SAF team via gh cli
2. Checks each repo for LICENSE or LICENSE.md
3. Determines correct template (CIS/DISA/Plain)
4. Updates to cleaned, standardized LICENSE.md
5. Verifies all changes
6. Handles forks, archived repos, rate limits, and errors

Usage:
    uv run python standardize_licenses.py --dry-run
    uv run python standardize_licenses.py --skip cis
    uv run python standardize_licenses.py --verify-only
    uv run python standardize_licenses.py --repo saf
    uv run python standardize_licenses.py --pattern '*-stig-baseline'
    uv run python standardize_licenses.py --skip-archived --resume-from nginx-baseline
    uv run python standardize_licenses.py --interactive
"""

import json
import logging
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import questionary
import typer
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table
from typing_extensions import Annotated

try:
    from jinja2 import (
        ChoiceLoader,
        Environment,
        FileSystemLoader,
        PrefixLoader,
        select_autoescape,
    )

    HAS_JINJA2 = True
except ImportError:
    HAS_JINJA2 = False


# Configuration with Pydantic Settings
class Settings(BaseSettings):
    """Application configuration loaded from environment variables or .env file.

    Configuration priority (highest to lowest):
    1. CLI flags (--org, --team, etc.)
    2. Environment variables (REPO_MINDER_ORGANIZATION, etc.)
    3. .env file
    4. Defaults
    """

    # GitHub Settings
    organization: str = Field(
        default="mitre", description="GitHub organization name (e.g., 'mitre', 'ansible-lockdown')"
    )
    team: str = Field(default="saf", description="GitHub team name within the organization")

    # Performance Settings
    delay: float = Field(
        default=0.5,
        ge=0.0,
        le=5.0,
        description="Delay between API calls in seconds (0.0-5.0)",
    )
    max_workers: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum parallel workers for verification (1-50)",
    )

    # Path Settings
    backup_dir: str = Field(default="backups", description="Directory to store LICENSE backups")
    templates_dir: str = Field(
        default="templates", description="Directory containing Jinja2 templates"
    )

    # Template Variables
    case_number: str = Field(
        default="18-3678", description="MITRE Approved for Public Release case number"
    )
    copyright_org: str = Field(
        default="The MITRE Corporation", description="Copyright holder organization name"
    )
    copyright_year: int = Field(
        default_factory=lambda: datetime.now().year,
        description="Copyright year (defaults to current year)",
    )
    org_office: str = Field(
        default="Contracts Management Office",
        description="Organization office/department name for LICENSE notices",
    )
    org_address: str = Field(
        default="7515 Colshire Drive, McLean, VA 22102-7539",
        description="Organization mailing address for LICENSE notices",
    )
    org_phone: str = Field(
        default="(703) 983-6000", description="Organization phone number for LICENSE notices"
    )
    org_short: str = Field(
        default="MITRE",
        description="Short organization name, used where approved legal text says 'MITRE' "
        "rather than 'The MITRE Corporation' (e.g. the AI-assisted disclosure)",
    )

    cc_license_url: str = Field(
        default="https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode",
        description="CC BY-NC-SA 4.0 legal code. Belongs here rather than in a "
        "campaign because the durable cis LICENSE template cites it directly.",
    )
    campaigns_dir: str = Field(
        default="campaigns",
        description="Directory searched when --campaign is given a bare name "
        "rather than a path. Campaign data is deliberately external to this tool.",
    )

    # Behavior Defaults
    skip_archived: bool = Field(default=False, description="Default: skip archived repositories")
    skip_forks: bool = Field(default=True, description="Default: skip forked repositories")
    ai_assisted: bool = Field(
        default=True, description="Include the AI-assisted development disclosure"
    )
    ai_disclosure_target: str = Field(
        default="notice",
        description="Which file carries the AI-assisted disclosure: 'notice', 'license', or "
        "'both'. Defaults to 'notice', which is where the clause is required; "
        "keeping it out of LICENSE keeps that file's diff to its own changes.",
    )

    @field_validator("ai_disclosure_target")
    @classmethod
    def _validate_ai_target(cls, v: str) -> str:
        allowed = {"notice", "license", "both"}
        if v not in allowed:
            raise ValueError(f"ai_disclosure_target must be one of {sorted(allowed)}, got {v!r}")
        return v

    # Logging
    log_level: str = Field(
        default="INFO", description="Logging level (DEBUG, INFO, WARNING, ERROR)"
    )

    # GitHub Authentication (optional - gh cli handles this)
    github_token: Optional[str] = Field(
        default=None, description="GitHub personal access token (optional)"
    )

    model_config = SettingsConfigDict(
        env_prefix="REPO_MINDER_",  # Reads REPO_MINDER_ORGANIZATION, etc.
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


# Initialize settings
settings = Settings()

# Setup logging with Rich handler
logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(message)s",
    datefmt="[%X]",
    handlers=[RichHandler(rich_tracebacks=True, markup=True)],
)
logger = logging.getLogger("repo_minder")

# Rich console for user-facing output (tables, panels, progress bars)
console = Console()
app = typer.Typer(
    name="repo-minder",
    help="Repository file standardization and compliance tool",
    add_completion=False,
)

# Template paths (use settings for custom location)
SCRIPT_DIR = Path(__file__).parent
TEMPLATES_DIR = (
    Path(settings.templates_dir)
    if Path(settings.templates_dir).is_absolute()
    else SCRIPT_DIR / settings.templates_dir
)

CAMPAIGNS_DIR = SCRIPT_DIR / "campaigns"


def load_repo_table(path: Path) -> Dict:
    """Load a reviewed per-repo campaign table (repos + excluded).

    The table is campaign data, so the caller names the file; the tool does
    not assume any particular campaign.
    """
    path = Path(path)
    if not path.exists():
        raise ValueError(f"Repo table not found: {path}")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# Filename variants per managed file type. First match wins; the first entry is
# also the canonical name a file gets normalized to.
LICENSE_VARIANTS = [
    "LICENSE.md",
    "LICENSE",
    "LICENSE.txt",
    "LICENCE.md",
    "LICENCE",
    "license.md",
    "license",
]
NOTICE_VARIANTS = ["NOTICE.md", "NOTICE", "NOTICE.txt", "notice.md", "notice"]
README_VARIANTS = ["README.md", "README", "README.rst", "readme.md"]
INSPEC_VARIANTS = ["inspec.yml", "inspec.yaml"]

# Template variables (from settings)
TEMPLATE_VARS = {
    "year": settings.copyright_year,
    "case_number": settings.case_number,
    "organization": settings.copyright_org,
    "org_office": settings.org_office,
    "org_address": settings.org_address,
    "org_phone": settings.org_phone,
    "ai_assisted": settings.ai_assisted,
}


class PatchRule:
    """A declarative, idempotent in-place edit to part of a file.

    LICENSE and NOTICE can be replaced wholesale from a template, but README
    and inspec.yml cannot -- every one is hand-written and unique, so only the
    specific claim text may be touched. A rule locates that text with `pattern`
    and swaps in `replacement` (a Jinja2 string rendered with the repo's vars).

    `applied_pattern` proves the edit is already in place, so a rerun is a
    no-op rather than a double-application. Match order matters: `pattern` is
    tried first, so a partially-patched file still gets its remaining claim
    fixed instead of being reported as done.
    """

    def __init__(
        self,
        name: str,
        pattern: str,
        replacement: str,
        applied_pattern: Optional[str] = None,
        flags: int = re.MULTILINE,
        required: bool = True,
        description: str = "",
    ):
        self.name = name
        self.pattern = pattern
        self.replacement = replacement
        self.applied_pattern = applied_pattern
        self.flags = flags
        self.required = required
        self.description = description

    def __repr__(self) -> str:
        return f"PatchRule({self.name!r})"


class PatchOutcome:
    """Result of running a rule set over one file's content."""

    def __init__(self, original: str):
        self.original = original
        self.content = original
        self.applied: List[str] = []
        self.already_applied: List[str] = []
        self.missing: List[str] = []
        self.optional_missing: List[str] = []

    @property
    def changed(self) -> bool:
        return self.content != self.original

    @property
    def clean(self) -> bool:
        """True when every required rule either applied or was already applied."""
        return not self.missing

    def summary(self) -> str:
        parts = []
        if self.applied:
            parts.append(f"{len(self.applied)} applied")
        if self.already_applied:
            parts.append(f"{len(self.already_applied)} already current")
        if self.missing:
            parts.append(f"{len(self.missing)} ANCHOR NOT FOUND")
        if self.optional_missing:
            parts.append(f"{len(self.optional_missing)} optional n/a")
        return ", ".join(parts) if parts else "no rules"


# Jinja2 environment for rendering short replacement strings. Explicitly not
# autoescaped: these render into Markdown and YAML, never HTML.
def _string_env():
    if not HAS_JINJA2:
        raise ImportError("Jinja2 is required. Install with: pip install jinja2")
    return Environment(autoescape=False, keep_trailing_newline=True)  # noqa: S701


def apply_patch_rules(content: str, rules: List[PatchRule], render_vars: Dict) -> PatchOutcome:
    """Apply a rule set to file content, returning the result and per-rule status.

    Pure function over strings -- no network, no disk -- so rules can be tested
    and previewed against cached repo content before anything is pushed.
    """
    env = _string_env()
    outcome = PatchOutcome(content)

    for rule in rules:
        regex = re.compile(rule.pattern, rule.flags)
        match = regex.search(outcome.content)

        if match:
            replacement = env.from_string(rule.replacement).render(**render_vars)
            # Substitute the single located occurrence literally; the
            # replacement is rendered text and must not be re-interpreted for
            # backreferences like \1 or \g<name>.
            start, end = match.span()
            outcome.content = outcome.content[:start] + replacement + outcome.content[end:]
            outcome.applied.append(rule.name)
            continue

        if rule.applied_pattern:
            # applied_pattern is templated too, so it can refer to the rendered
            # value it should find. `benchmark_re` is the regex-escaped form.
            applied = env.from_string(rule.applied_pattern).render(**render_vars)
            if re.search(applied, outcome.content, rule.flags):
                outcome.already_applied.append(rule.name)
                continue

        if rule.required:
            outcome.missing.append(rule.name)
        else:
            outcome.optional_missing.append(rule.name)

    return outcome


# --- Campaign loading --------------------------------------------------------
#
# A campaign is DATA, not code: the text to write, the repos to write it to and
# the business decisions behind both live in a campaign directory outside this
# tool. That keeps this module reusable by any organisation and keeps one
# organisation's decisions out of a public repository.

# Exposed to campaign patterns as {PARA_END}: end of a Markdown paragraph --
# a blank line, the start of a heading, or end of file. Provided as a macro so
# campaigns do not hand-copy it, and so a paragraph match can never swallow the
# section that follows.
PARA_END = r"(?=\n[ \t]*\n|\n[ \t]*#|\Z)"

_FLAG_NAMES = {
    "MULTILINE": re.MULTILINE,
    "DOTALL": re.DOTALL,
    "IGNORECASE": re.IGNORECASE,
    "VERBOSE": re.VERBOSE,
}

CAMPAIGN_MANIFEST = "campaign.json"


def _rule_from_dict(data: Dict) -> PatchRule:
    """Build a PatchRule from its manifest form, validating as we go."""
    for key in ("name", "pattern", "replacement"):
        if key not in data:
            raise ValueError(f"patch rule is missing required key {key!r}: {data}")

    flags = 0
    for flag_name in data.get("flags", []):
        if flag_name not in _FLAG_NAMES:
            raise ValueError(
                f"rule {data['name']!r}: unknown regex flag {flag_name!r}; "
                f"expected any of {sorted(_FLAG_NAMES)}"
            )
        flags |= _FLAG_NAMES[flag_name]

    pattern = data["pattern"].replace("{PARA_END}", PARA_END)
    try:
        re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"rule {data['name']!r} has an invalid pattern: {exc}") from exc

    applied = data.get("applied_pattern")
    if applied:
        applied = applied.replace("{PARA_END}", PARA_END)

    return PatchRule(
        name=data["name"],
        pattern=pattern,
        replacement=data["replacement"],
        applied_pattern=applied,
        flags=flags,
        required=data.get("required", True),
        description=data.get("description", ""),
    )


def load_campaign(path: Path) -> Dict:
    """Load a campaign directory into a descriptor the engine can run.

    `path` is a campaign directory containing campaign.json. Rules arrive as
    data and are compiled here, so a malformed campaign fails loudly at load
    time rather than part-way through a run.
    """
    path = Path(path)
    manifest_path = path / CAMPAIGN_MANIFEST if path.is_dir() else path
    if not manifest_path.exists():
        raise ValueError(f"No campaign manifest at {manifest_path}")

    with open(manifest_path, encoding="utf-8") as fh:
        manifest = json.load(fh)

    campaign_dir = manifest_path.parent
    for key in ("name", "notice_template", "branch", "commit_messages"):
        if key not in manifest:
            raise ValueError(f"{manifest_path}: campaign is missing required key {key!r}")

    campaign = dict(manifest)
    campaign["dir"] = campaign_dir
    campaign.setdefault("license_template", "plain")
    campaign.setdefault("vars", {})
    campaign.setdefault("pr_title", f"docs: {manifest['name']}")
    campaign.setdefault("pr_body", "")

    # The repo table may be inline, or a sibling file named by the manifest.
    repos = manifest.get("repos")
    if isinstance(repos, str):
        campaign["table"] = campaign_dir / repos
    elif isinstance(repos, dict):
        campaign["table"] = None
        campaign["repo_table"] = repos
    else:
        raise ValueError(f"{manifest_path}: 'repos' must be a filename or an inline object")

    campaign["readme_rule_sets"] = {
        family: [_rule_from_dict(r) for r in rules]
        for family, rules in manifest.get("readme_rule_sets", {}).items()
    }
    campaign["inspec_rules"] = [_rule_from_dict(r) for r in manifest.get("inspec_rules", [])]

    return campaign


def resolve_campaign(name_or_path: str, campaigns_dir: Optional[Path] = None) -> Dict:
    """Resolve --campaign, which may be a path or a name under campaigns_dir."""
    candidate = Path(name_or_path)
    if candidate.exists():
        return load_campaign(candidate)

    base = Path(campaigns_dir) if campaigns_dir else CAMPAIGNS_DIR
    candidate = base / name_or_path
    if candidate.exists():
        return load_campaign(candidate)

    raise ValueError(
        f"Campaign {name_or_path!r} not found. Looked for a path, and for "
        f"{candidate}. Point --campaign at a campaign directory, or set "
        f"REPO_MINDER_CAMPAIGNS_DIR."
    )


class RepoMinder:
    """Repository file standardization and compliance tool."""

    def __init__(
        self,
        dry_run=False,
        skip_templates=None,
        skip_archived=None,
        delay=None,
        organization=None,
        team=None,
        max_workers=None,
        ai_assisted=None,
        ai_disclosure_target=None,
        skip_forks=None,
    ):
        # Use provided values or fall back to global settings
        self.organization = organization or settings.organization
        self.team = team or settings.team
        self.dry_run = dry_run
        self.skip_templates = skip_templates or []
        self.skip_archived = skip_archived if skip_archived is not None else settings.skip_archived
        self.skip_forks = skip_forks if skip_forks is not None else settings.skip_forks
        self.delay = delay if delay is not None else settings.delay
        self.max_workers = max_workers if max_workers is not None else settings.max_workers
        self.ai_assisted = ai_assisted if ai_assisted is not None else settings.ai_assisted
        self.ai_disclosure_target = (
            ai_disclosure_target
            if ai_disclosure_target is not None
            else settings.ai_disclosure_target
        )
        self.quiet_mode = False  # Suppress per-repo messages in bulk operations
        self.stats = {
            "total": 0,
            "updated": 0,
            "created": 0,
            "renamed": 0,
            "unchanged": 0,
            "skipped": 0,
            "failed": 0,
            "verified": 0,
            "forks": 0,
            "archived": 0,
        }
        self.results = []
        self.dry_run_plan = []  # Store dry-run actions

        # Load templates using Jinja2
        if not HAS_JINJA2:
            raise ImportError("Jinja2 is required. Install with: pip install jinja2")

        env = Environment(
            loader=FileSystemLoader(TEMPLATES_DIR),
            autoescape=select_autoescape(),
            trim_blocks=True,
            lstrip_blocks=True,
            # Templates end with a newline and the rendered text is committed
            # verbatim, so keep it rather than writing files with no final
            # newline.
            keep_trailing_newline=True,
        )

        # The AI disclosure is routed to one file, not duplicated across both.
        target = self.ai_disclosure_target
        license_ai = self.ai_assisted and target in ("license", "both")
        notice_ai = self.ai_assisted and target in ("notice", "both")

        base_vars = {
            "year": settings.copyright_year,
            "case_number": settings.case_number,
            "organization": settings.copyright_org,
            "org_office": settings.org_office,
            "org_address": settings.org_address,
            "org_phone": settings.org_phone,
            "org_short": settings.org_short,
            "cc_license_url": settings.cc_license_url,
        }
        self.base_vars = base_vars

        # Build template vars with instance-specific ai_assisted value
        template_vars = {**base_vars, "ai_assisted": license_ai}

        # Render each LICENSE template type
        self.templates = {
            "cis": env.get_template("cis.j2").render(**template_vars),
            "disa": env.get_template("disa.j2").render(**template_vars),
            "plain": env.get_template("plain.j2").render(**template_vars),
        }

        # NOTICE is replaced wholesale like LICENSE: the ones that exist in the
        # wild are mutually different, so there is no canonical text to patch
        # into. Only the durable base NOTICE is rendered here; a campaign's own
        # NOTICE template lives with the campaign and is rendered on demand by
        # campaign_plan_kwargs(), keyed by campaign name rather than by LICENSE
        # template category.
        self.notice_vars = {**base_vars, "ai_assisted": notice_ai}
        self.notice_base = env.get_template("notice.j2").render(**self.notice_vars)
        self.notice_templates: Dict[str, str] = {}

    def get_saf_repos(self) -> List[str]:
        """Get list of all team repos via gh cli."""
        logger.info(f"Fetching {self.organization}/{self.team} team repositories...")
        result = subprocess.run(
            [
                "gh",
                "api",
                f"orgs/{self.organization}/teams/{self.team}/repos",
                "--paginate",
                "--jq",
                ".[].name",
            ],
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            raise ValueError(
                f"Failed to fetch {self.organization}/{self.team} team repositories. "
                "Make sure you're authenticated with 'gh auth login'"
            )

        repos = [line.strip() for line in result.stdout.strip().split("\n")]
        logger.info(f"Found {len(repos)} repos in {self.organization}/{self.team} team")
        return repos

    def check_file(
        self, repo_name: str, variants: List[str]
    ) -> Tuple[Optional[str], Optional[str]]:
        """Find the first of `variants` that exists in the repo.

        Used for every managed file type (LICENSE, NOTICE, README, inspec.yml)
        so filename-variant handling lives in one place.

        Returns:
            (file_path, sha) for the first variant found, else (None, None)
        """
        for filename in variants:
            result = subprocess.run(
                [
                    "gh",
                    "api",
                    f"repos/{self.organization}/{repo_name}/contents/{filename}",
                    "--jq",
                    '{"sha": .sha, "content": .content}',
                ],
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                data = json.loads(result.stdout)
                return (filename, data["sha"])

        return (None, None)

    def check_license_file(self, repo_name: str) -> Tuple[Optional[str], Optional[str]]:
        """Check which LICENSE file exists.

        Returns:
            (file_path, sha) if exists, (None, None) if not
        """
        return self.check_file(repo_name, LICENSE_VARIANTS)

    def get_file_content(self, repo_name: str, file_path: str) -> str:
        """Read and base64-decode any file from the repo's default branch."""
        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{self.organization}/{repo_name}/contents/{file_path}",
                "--jq",
                ".content",
            ],
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            raise ValueError(f"Failed to read {file_path} from repository")

        # Decode base64
        import base64

        content_b64 = result.stdout.strip().strip('"')
        return base64.b64decode(content_b64).decode("utf-8")

    def get_license_content(self, repo_name: str, file_path: str) -> str:
        """Get current LICENSE file content."""
        return self.get_file_content(repo_name, file_path)

    def put_file(
        self,
        repo_name: str,
        file_path: str,
        content: str,
        message: str,
        branch: str,
        sha: Optional[str] = None,
    ) -> bool:
        """Create or update any file via the GitHub contents API.

        Passing `sha` updates an existing file; omitting it creates a new one.
        """
        if self.dry_run:
            if not self.quiet_mode:
                verb = "update" if sha else "create"
                console.print(f"  [yellow][DRY RUN] Would {verb} {file_path}[/yellow]")
            return True

        import base64

        content_b64 = base64.b64encode(content.encode("utf-8")).decode("utf-8")

        cmd = [
            "gh",
            "api",
            f"repos/{self.organization}/{repo_name}/contents/{file_path}",
            "-X",
            "PUT",
            "-F",
            f"message={message}",
            "-F",
            f"content={content_b64}",
            "-F",
            f"branch={branch}",
        ]
        if sha:
            cmd.extend(["-F", f"sha={sha}"])

        result = subprocess.run(cmd, capture_output=True, text=True)

        if result.returncode != 0:
            console.print(f"  [red]❌ Failed to write {file_path}: {result.stderr}[/red]")
            return False

        return True

    def delete_file(self, repo_name: str, file_path: str, message: str, branch: str) -> bool:
        """Delete any file via the GitHub contents API."""
        if self.dry_run:
            if not self.quiet_mode:
                console.print(f"  [yellow][DRY RUN] Would delete {file_path}[/yellow]")
            return True

        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{self.organization}/{repo_name}/contents/{file_path}",
                "--jq",
                ".sha",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return False  # File doesn't exist

        sha = result.stdout.strip().strip('"')
        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{self.organization}/{repo_name}/contents/{file_path}",
                "-X",
                "DELETE",
                "-F",
                f"message={message}",
                "-F",
                f"sha={sha}",
                "-F",
                f"branch={branch}",
            ],
            capture_output=True,
        )
        return result.returncode == 0

    def is_cis_baseline_repo(self, repo_name: str) -> bool:
        """Check if repo is an actual CIS baseline/hardening implementation."""
        name_lower = repo_name.lower()

        # Exclude SAF tools, ingestion utilities, demos, general tools
        excludes = ["saf-", "tool", "ingestion", "demo-", "helloworld-", "sample-"]
        if any(ex in name_lower for ex in excludes):
            return False

        # Must have "cis" AND ("baseline" OR "hardening")
        # Patterns: *-cis-baseline, cis-*-baseline, *-cis-hardening, cis-*-hardening
        has_cis = "cis" in name_lower
        has_baseline_or_hardening = "baseline" in name_lower or "hardening" in name_lower

        return has_cis and has_baseline_or_hardening

    def is_disa_baseline_repo(self, repo_name: str) -> bool:
        """Check if repo is an actual DISA STIG/SRG baseline implementation."""
        name_lower = repo_name.lower()
        # Exclude stigready, SAF tools, training, demos, samples
        excludes = ["stigready", "demo-", "helloworld-", "sample-"]
        if any(ex in name_lower for ex in excludes):
            return False
        if "saf-" in name_lower and "-baseline" not in name_lower:
            return False
        if "training" in name_lower and "-baseline" not in name_lower:
            return False

        disa_patterns = [
            "-stig-baseline",
            "-srg-baseline",
        ]
        return any(pattern in name_lower for pattern in disa_patterns)

    def detect_template_type(self, content: str = None, repo_name: str = None) -> str:
        """Detect which template to use based on content and repo name.

        Strategy:
        1. Check repo name first (most reliable)
        2. If existing LICENSE has wrong third-party section, fix it
        3. Default to plain for tools/utilities

        Returns:
            'cis', 'disa', or 'plain'
        """
        # Detect from repo name (most reliable)
        if repo_name:
            if self.is_cis_baseline_repo(repo_name):
                return "cis"
            elif self.is_disa_baseline_repo(repo_name):
                return "disa"

        # If we have content, verify it matches repo name
        # (This catches incorrectly licensed repos)
        if content and repo_name:
            has_cis_content = "CIS Benchmarks" in content
            has_disa_content = "DISA STIGs" in content or "DISA IASE" in content

            # If LICENSE claims CIS/DISA but repo is a tool → Fix to plain
            if (
                (has_cis_content or has_disa_content)
                and not self.is_cis_baseline_repo(repo_name)
                and not self.is_disa_baseline_repo(repo_name)
            ):
                return "plain"  # Fix incorrect LICENSE

        return "plain"

    def get_repo_metadata(self, repo_name: str) -> Dict:
        """Get repo metadata (fork status, archived status, default branch)."""
        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{self.organization}/{repo_name}",
                "--jq",
                '{"fork": .fork, "archived": .archived, "default_branch": .default_branch}',
            ],
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            # Friendly error message instead of raw exception
            if "Not Found" in result.stderr or "Could not resolve" in result.stderr:
                raise ValueError(
                    f"Repository '{self.organization}/{repo_name}' not found or you don't have access to it"
                )
            else:
                raise ValueError(f"Failed to get repository metadata: {result.stderr.strip()}")

        return json.loads(result.stdout)

    def get_default_branch(self, repo_name: str) -> str:
        """Get default branch for repo."""
        result = subprocess.run(
            ["gh", "api", f"repos/{self.organization}/{repo_name}", "--jq", ".default_branch"],
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            raise ValueError("Failed to get default branch for repository")

        return result.stdout.strip().strip('"')

    def create_license(self, repo_name: str, template_type: str, branch: str):
        """Create new LICENSE.md file."""
        template = self.templates[template_type]

        if self.dry_run:
            if not self.quiet_mode:
                console.print(
                    f"  [yellow][DRY RUN] Would create LICENSE.md using {template_type} template[/yellow]"
                )
            return True

        return self.put_file(
            repo_name,
            "LICENSE.md",
            template,
            "docs: add LICENSE.md [skip ci]",
            branch,
        )

    def update_license(
        self, repo_name: str, template_type: str, old_file: str, sha: str, branch: str
    ):
        """Update or create LICENSE.md file."""
        template = self.templates[template_type]

        if self.dry_run:
            if not self.quiet_mode:
                console.print(
                    f"  [yellow][DRY RUN] Would update {old_file} → LICENSE.md using {template_type} template[/yellow]"
                )
            return True

        if old_file == "LICENSE.md":
            success = self.put_file(
                repo_name,
                "LICENSE.md",
                template,
                "docs: clean up LICENSE.md formatting [skip ci]",
                branch,
                sha=sha,
            )
        else:
            success = self.put_file(
                repo_name,
                "LICENSE.md",
                template,
                "docs: add LICENSE.md [skip ci]",
                branch,
            )

        if not success:
            return False

        # Delete old LICENSE if it existed
        if old_file == "LICENSE":
            self.delete_old_license(repo_name, branch)

        return True

    def delete_old_license(self, repo_name: str, branch: str):
        """Delete old LICENSE file (no .md extension)."""
        self.delete_file(
            repo_name,
            "LICENSE",
            "docs: rename LICENSE to LICENSE.md [skip ci]",
            branch,
        )

    # --- Multi-file campaign planning ----------------------------------------

    def build_render_vars(
        self, repo_name: str, entry: Dict, extra_vars: Optional[Dict] = None
    ) -> Dict:
        """Build the Jinja2 vars for one repo's replacements.

        `extra_vars` carries the campaign's own variables, which belong to the
        campaign data rather than to this tool's settings.
        """
        benchmark = entry.get("benchmark", "")
        return {
            **self.base_vars,
            **(extra_vars or {}),
            "repo": repo_name,
            "benchmark": benchmark,
            # Regex-escaped form, for applied_pattern checks that need to look
            # for the rendered designation without it being read as a pattern.
            "benchmark_re": re.escape(benchmark),
            "benchmark_date": entry.get("benchmark_date", ""),
            "baseline_url": entry.get("baseline_url", ""),
        }

    def plan_file_changes(
        self,
        repo_name: str,
        entry: Dict,
        contents: Dict[str, Optional[str]],
        license_template: str = "plain",
        notice_content: Optional[str] = None,
        readme_rule_sets: Optional[Dict[str, List[PatchRule]]] = None,
        inspec_rules: Optional[List[PatchRule]] = None,
        extra_vars: Optional[Dict] = None,
    ) -> Dict:
        """Work out what would change in one repo, without touching the network.

        `contents` maps a managed file type ("license", "notice", "readme",
        "inspec") to its current text, or None when the file is absent. Keeping
        this a pure function means the whole fleet can be previewed against
        cached content before anything is pushed.

        `license_template` names a durable LICENSE category; `notice_content`
        is already-rendered NOTICE text, because a campaign's NOTICE template
        lives with the campaign rather than in templates/. Both, plus the rule
        sets, are arguments rather than hardcoded, so this plans any campaign.

        Returns a dict of file type -> {action, new_content, outcome, problems}.
        """
        want = entry.get("files", [])
        render_vars = self.build_render_vars(repo_name, entry, extra_vars)
        readme_rule_sets = readme_rule_sets if readme_rule_sets is not None else {}
        inspec_rules = inspec_rules if inspec_rules is not None else []
        plan: Dict[str, Dict] = {}

        def record(kind, action, new_content=None, outcome=None, problems=None):
            plan[kind] = {
                "action": action,
                "new_content": new_content,
                "outcome": outcome,
                "problems": problems or [],
            }

        # LICENSE and NOTICE: whole-file renders from the named templates.
        for kind, template in (
            ("license", self.templates.get(license_template)),
            ("notice", notice_content),
        ):
            if kind not in want:
                continue
            current = contents.get(kind)
            if current is None:
                record(kind, "create", template)
            elif current.strip() == (template or "").strip():
                record(kind, "unchanged", template)
            else:
                record(kind, "update", template)

        # README: in-place, per-family anchored edits.
        if "readme" in want:
            family = entry.get("family")
            current = contents.get("readme")
            if current is None:
                record("readme", "missing_file", problems=["README not found"])
            elif not family:
                record("readme", "skip", problems=["no family assigned (nothing to patch)"])
            elif family not in readme_rule_sets:
                record("readme", "error", problems=[f"unknown family {family!r}"])
            else:
                outcome = apply_patch_rules(current, readme_rule_sets[family], render_vars)
                record(
                    "readme",
                    "update" if outcome.changed else "unchanged",
                    outcome.content,
                    outcome,
                    [f"anchor not found: {n}" for n in outcome.missing],
                )

        # inspec.yml: replace only the summary scalar.
        if "inspec" in want:
            current = contents.get("inspec")
            if current is None:
                record("inspec", "missing_file", problems=["inspec.yml not found"])
            else:
                outcome = apply_patch_rules(current, inspec_rules, render_vars)
                record(
                    "inspec",
                    "update" if outcome.changed else "unchanged",
                    outcome.content,
                    outcome,
                    [f"anchor not found: {n}" for n in outcome.missing],
                )

        return plan

    def campaign_plan_kwargs(self, campaign: Dict) -> Dict:
        """Render a campaign's own templates and return plan_file_changes kwargs.

        Campaign templates load under a "campaign/" prefix so that a campaign
        file may share a name with a durable one, and can `extend` it: a
        campaign's notice.j2 extends templates/notice.j2. Without the prefix
        both names resolve to the campaign file and the extend recurses until
        the stack runs out.
        """
        name = campaign["name"]
        if name not in self.notice_templates:
            env = Environment(
                loader=ChoiceLoader(
                    [
                        FileSystemLoader(str(TEMPLATES_DIR)),
                        PrefixLoader({"campaign": FileSystemLoader(str(campaign["dir"]))}),
                    ]
                ),
                autoescape=select_autoescape(),
                trim_blocks=True,
                lstrip_blocks=True,
                keep_trailing_newline=True,
            )
            self.notice_templates[name] = env.get_template(
                f"campaign/{campaign['notice_template']}"
            ).render(**{**self.notice_vars, **campaign.get("vars", {})})

        return {
            "license_template": campaign["license_template"],
            "notice_content": self.notice_templates[name],
            "readme_rule_sets": campaign["readme_rule_sets"],
            "inspec_rules": campaign["inspec_rules"],
            "extra_vars": campaign.get("vars", {}),
        }

    def fetch_contents(self, repo_name: str, entry: Dict) -> Dict[str, Optional[str]]:
        """Read the current text of every managed file this repo needs."""
        variant_map = {
            "license": LICENSE_VARIANTS,
            "notice": NOTICE_VARIANTS,
            "readme": README_VARIANTS,
            "inspec": INSPEC_VARIANTS,
        }
        contents: Dict[str, Optional[str]] = {}
        self.managed_paths: Dict[str, Tuple[Optional[str], Optional[str]]] = getattr(
            self, "managed_paths", {}
        )
        for kind in entry.get("files", []):
            path, sha = self.check_file(repo_name, variant_map[kind])
            self.managed_paths[f"{repo_name}:{kind}"] = (path, sha)
            contents[kind] = self.get_file_content(repo_name, path) if path else None
        return contents

    # --- Applying a planned change -------------------------------------------

    # Files normalized to a canonical name when an older variant is found.
    # READMEs and inspec.yml keep whatever name they already have.
    CANONICAL_NAMES = {"license": "LICENSE.md", "notice": "NOTICE.md"}

    def get_branch_sha(self, repo_name: str, branch: str) -> Optional[str]:
        """Return the head commit SHA of a branch, or None if it is absent."""
        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{self.organization}/{repo_name}/git/ref/heads/{branch}",
                "--jq",
                ".object.sha",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return None
        return result.stdout.strip().strip('"') or None

    def create_branch(self, repo_name: str, branch: str, base_branch: str) -> bool:
        """Create `branch` at the head of `base_branch`. True if it now exists."""
        if self.get_branch_sha(repo_name, branch):
            return True  # Already there; reuse it so a retry is not a failure.

        base_sha = self.get_branch_sha(repo_name, base_branch)
        if not base_sha:
            console.print(f"  [red]❌ Base branch {base_branch!r} not found[/red]")
            return False

        if self.dry_run:
            if not self.quiet_mode:
                console.print(
                    f"  [yellow][DRY RUN] Would create branch {branch} "
                    f"from {base_branch}@{base_sha[:7]}[/yellow]"
                )
            return True

        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{self.organization}/{repo_name}/git/refs",
                "-X",
                "POST",
                "-f",
                f"ref=refs/heads/{branch}",
                "-f",
                f"sha={base_sha}",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            console.print(f"  [red]❌ Could not create branch {branch}: {result.stderr}[/red]")
            return False
        return True

    def open_pull_request(
        self, repo_name: str, head: str, base: str, title: str, body: str
    ) -> Optional[str]:
        """Open a PR and return its URL. Returns the existing URL if one is open."""
        existing = subprocess.run(
            [
                "gh",
                "pr",
                "list",
                "--repo",
                f"{self.organization}/{repo_name}",
                "--head",
                head,
                "--state",
                "open",
                "--json",
                "url",
                "--jq",
                ".[0].url // empty",
            ],
            capture_output=True,
            text=True,
        )
        if existing.returncode == 0 and existing.stdout.strip():
            return existing.stdout.strip()

        if self.dry_run:
            if not self.quiet_mode:
                console.print(f"  [yellow][DRY RUN] Would open PR {head} -> {base}[/yellow]")
            return None

        result = subprocess.run(
            [
                "gh",
                "pr",
                "create",
                "--repo",
                f"{self.organization}/{repo_name}",
                "--base",
                base,
                "--head",
                head,
                "--title",
                title,
                "--body",
                body,
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            console.print(f"  [red]❌ Could not open PR: {result.stderr}[/red]")
            return None
        return result.stdout.strip().splitlines()[-1] if result.stdout.strip() else None

    def apply_file_changes(
        self,
        repo_name: str,
        entry: Dict,
        plan: Dict,
        campaign: Dict,
        branch: Optional[str] = None,
        base_branch: Optional[str] = None,
        open_pr: bool = True,
        force: bool = False,
    ) -> Dict:
        """Commit a plan to a new branch and open a PR. Never writes to the base.

        Refuses up front, before any write, when:
          - the plan reports a problem (a missing anchor means the file is not
            the shape the rules expect, so the edit cannot be trusted);
          - the repo's benchmark designation is still flagged needs_review;
          - the target branch is the repo's default branch.
        `force` overrides the first two. Nothing overrides the third.
        """
        result: Dict = {
            "repo": repo_name,
            "branch": None,
            "commits": [],
            "pr": None,
            "status": "pending",
            "refused": [],
        }

        problems = [p for info in plan.values() for p in info["problems"]]
        if problems and not force:
            result["status"] = "refused"
            result["refused"] = problems
            return result

        if entry.get("needs_review") and not force:
            result["status"] = "refused"
            result["refused"] = ["benchmark designation is flagged needs_review"]
            return result

        metadata = self.get_repo_metadata(repo_name)
        base = base_branch or metadata["default_branch"]
        target = branch or campaign["branch"]

        if target == base:
            result["status"] = "refused"
            result["refused"] = [
                f"refusing to commit directly to the base branch {base!r}; "
                "this campaign always goes through a branch and PR"
            ]
            return result

        writable = {
            kind: info for kind, info in plan.items() if info["action"] in ("create", "update")
        }
        if not writable:
            result["status"] = "unchanged"
            return result

        if not self.create_branch(repo_name, target, base):
            result["status"] = "failed"
            return result
        result["branch"] = target

        messages = campaign["commit_messages"]
        for kind in ("license", "notice", "readme", "inspec"):
            info = writable.get(kind)
            if not info:
                continue

            found_path, sha = self.managed_paths.get(f"{repo_name}:{kind}", (None, None))
            canonical = self.CANONICAL_NAMES.get(kind)
            # Writing to the canonical name means the old variant is a
            # different path, so there is no blob sha to supply and the old
            # file has to be removed afterwards.
            if canonical and found_path and found_path != canonical:
                write_path, write_sha, stale = canonical, None, found_path
            else:
                write_path, write_sha, stale = (found_path or canonical), sha, None

            ok = self.put_file(
                repo_name,
                write_path,
                info["new_content"],
                f"{messages[kind]} [skip ci]",
                target,
                sha=write_sha,
            )
            if not ok:
                result["status"] = "failed"
                return result
            result["commits"].append(write_path)

            if stale:
                self.delete_file(
                    repo_name,
                    stale,
                    f"docs: rename {stale} to {write_path} [skip ci]",
                    target,
                )
                result["commits"].append(f"-{stale}")

        if open_pr:
            result["pr"] = self.open_pull_request(
                repo_name,
                target,
                base,
                campaign["pr_title"],
                campaign["pr_body"],
            )

        result["status"] = "dry_run" if self.dry_run else "success"
        return result

    def verify_license(self, repo_name: str) -> bool:
        """Verify repo has any LICENSE file variant."""
        file_path, _ = self.check_license_file(repo_name)
        # Accept any LICENSE file (will be standardized to LICENSE.md)
        return file_path is not None

    def process_repo(self, repo_name: str) -> Dict:
        """Process a single repository.

        Returns:
            dict with result info
        """
        result = {
            "repo": repo_name,
            "status": "pending",
            "template": None,
            "action": None,
            "error": None,
        }

        try:
            # Get repo metadata (fork, archived, branch)
            metadata = self.get_repo_metadata(repo_name)

            # Skip forks by default -- their text is usually upstream-owned.
            # Honours the skip_forks setting rather than hard-skipping, because
            # some forks (e.g. the cms-ars-5.0-* overlays, forked from an org
            # the team was working for at the time) are ours to maintain.
            if metadata["fork"] and self.skip_forks:
                result["status"] = "skipped"
                result["action"] = "fork"
                self.stats["forks"] += 1
                self.stats["skipped"] += 1
                return result

            # Skip archived repos if requested
            if metadata["archived"] and self.skip_archived:
                result["status"] = "skipped"
                result["action"] = "archived"
                self.stats["archived"] += 1
                self.stats["skipped"] += 1
                return result

            # Check what LICENSE file exists
            file_path, sha = self.check_license_file(repo_name)
            branch = metadata["default_branch"]

            if file_path is None:
                # No license - detect template from repo name and create
                template_type = self.detect_template_type(content=None, repo_name=repo_name)
                result["template"] = template_type
                success = self.create_license(repo_name, template_type, branch)
                if success:
                    result["status"] = "success"
                    result["action"] = "created"
                    self.stats["created"] += 1
                else:
                    result["status"] = "failed"
                    result["error"] = "Failed to create LICENSE.md"
                    self.stats["failed"] += 1
                return result

            # Get current content and detect template type
            content = self.get_license_content(repo_name, file_path)
            template_type = self.detect_template_type(content=content, repo_name=repo_name)
            result["template"] = template_type

            # Check if should skip this template type
            if template_type in self.skip_templates:
                result["status"] = "skipped"
                result["action"] = f"skip_{template_type}"
                self.stats["skipped"] += 1
                return result

            # Check if LICENSE already matches our template (skip if unchanged)
            expected_template = self.templates[template_type]
            if content.strip() == expected_template.strip():
                result["status"] = "success"  # Success, no action needed
                result["action"] = "unchanged"
                self.stats["unchanged"] = self.stats.get("unchanged", 0) + 1
                return result

            # Layer 3: Backup original LICENSE if enabled (only if updating)
            if hasattr(self, "backup_dir") and self.backup_dir:
                backup_file = self.backup_dir / f"{repo_name}.{file_path}"
                backup_file.write_text(content)
                console.print(f"  [dim]📦 Backed up to {backup_file.name}[/dim]")

            # Update the license
            success = self.update_license(repo_name, template_type, file_path, sha, branch)

            if success:
                if file_path == "LICENSE":
                    result["action"] = "renamed"
                    self.stats["renamed"] += 1
                elif file_path == "LICENSE.md":
                    result["action"] = "updated"
                    self.stats["updated"] += 1
                result["status"] = "success"
            else:
                result["status"] = "failed"
                self.stats["failed"] += 1

        except Exception as e:
            result["status"] = "failed"
            result["error"] = str(e)
            self.stats["failed"] += 1

        return result

    def analyze_repo_status(self, repo_name: str) -> Dict:
        """Analyze a single repo's LICENSE status (for parallel execution)."""
        try:
            file_path, sha = self.check_license_file(repo_name)

            if not file_path:
                # No LICENSE file
                template_type = self.detect_template_type(content=None, repo_name=repo_name)
                return {
                    "repo": repo_name,
                    "status": "missing",
                    "template": template_type,
                    "detail": f"No LICENSE found, will create ({template_type.upper()})",
                }

            # Has a LICENSE file - check if it matches template
            content = self.get_license_content(repo_name, file_path)
            template_type = self.detect_template_type(content=content, repo_name=repo_name)
            expected = self.templates[template_type]

            if content.strip() == expected.strip():
                # Perfect match
                return {
                    "repo": repo_name,
                    "status": "correct",
                    "template": template_type,
                    "file": file_path,
                    "detail": f"Has {file_path} ({template_type.upper()})",
                }
            else:
                # Needs update
                if file_path != "LICENSE.md":
                    reason = f"Has {file_path}, needs rename + update ({template_type.upper()})"
                else:
                    reason = f"Has LICENSE.md, needs formatting cleanup ({template_type.upper()})"

                return {
                    "repo": repo_name,
                    "status": "needs_update",
                    "template": template_type,
                    "file": file_path,
                    "detail": reason,
                }

        except Exception as e:
            return {
                "repo": repo_name,
                "status": "error",
                "detail": str(e),
            }

    def verify_all(self, repos: List[str]):
        """Verify all repos have LICENSE files (parallel execution)."""
        console.print("\n")
        console.print(Panel.fit("[bold cyan]Verification[/bold cyan]", border_style="cyan"))
        console.print()

        results = []

        # Parallel verification with progress bar
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("Verifying LICENSE files...", total=len(repos))

            # Use ThreadPoolExecutor for parallel checking (configurable workers)
            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                # Submit all repos for checking
                future_to_repo = {
                    executor.submit(self.analyze_repo_status, repo): repo for repo in repos
                }

                # Collect results as they complete
                for future in as_completed(future_to_repo):
                    result = future.result()
                    results.append(result)
                    progress.update(
                        task, description=f"[{len(results)}/{len(repos)}] Checked {result['repo']}"
                    )
                    progress.advance(task)

        console.print()

        # Group results
        correct = [r for r in results if r["status"] == "correct"]
        needs_update = [r for r in results if r["status"] == "needs_update"]
        missing = [r for r in results if r["status"] == "missing"]
        errors = [r for r in results if r["status"] == "error"]

        self.stats["verified"] = len(correct)

        # Show grouped results
        if correct:
            console.print(f"[green]✅ CORRECT ({len(correct)} repos)[/green]")
            for r in correct[:5]:  # Show first 5
                console.print(f"  [dim]• {r['repo']}: {r['file']} ({r['template'].upper()})[/dim]")
            if len(correct) > 5:
                console.print(f"  [dim]... and {len(correct) - 5} more[/dim]")
            console.print()

        if needs_update:
            table = Table(title=f"⚠️  NEEDS UPDATE ({len(needs_update)} repos)")
            table.add_column("Repository", style="cyan")
            table.add_column("Issue", style="yellow")

            for r in needs_update[:20]:
                table.add_row(r["repo"], r["detail"])

            console.print(table)
            if len(needs_update) > 20:
                console.print(f"\n[dim]... and {len(needs_update) - 20} more[/dim]")
            console.print()

        if missing:
            table = Table(title=f"❌ MISSING LICENSE ({len(missing)} repos)")
            table.add_column("Repository", style="cyan")
            table.add_column("Will Create", style="yellow")

            for r in missing[:20]:
                table.add_row(r["repo"], r["template"].upper())

            console.print(table)
            if len(missing) > 20:
                console.print(f"\n[dim]... and {len(missing) - 20} more[/dim]")
            console.print()
            console.print("[cyan]💡 Tip: Run without --verify-only to create LICENSE files[/cyan]")

        if errors:
            console.print(f"\n[red]❌ ERRORS ({len(errors)} repos)[/red]")
            for r in errors:
                console.print(f"  - {r['repo']}: {r['detail']}")

        # Summary
        console.print()
        summary = Panel.fit(
            f"[bold]Verification Complete[/bold]\n\n"
            f"[green]✅ Correct:[/green] {len(correct)}\n"
            f"[yellow]⚠️  Needs Update:[/yellow] {len(needs_update)}\n"
            f"[red]❌ Missing:[/red] {len(missing)}",
            title="Summary",
            border_style="cyan",
        )
        console.print(summary)

    def save_dry_run_plan(self, output_format="txt", output_file=None):
        """Save dry-run plan to file for review.

        Args:
            output_format: Output format ('txt', 'json', 'csv')
            output_file: Custom output filename (default: dry_run_plan.{format})
        """
        if not self.dry_run or not self.results:
            return

        # Text format
        if output_format == "txt":
            plan_file = Path(output_file) if output_file else Path("dry_run_plan.txt")
            with open(plan_file, "w") as f:
                f.write("DRY RUN PLAN - Review before executing\n")
                f.write("=" * 70 + "\n\n")

                # Group by action type
                by_action = {}
                for r in self.results:
                    if r["status"] == "success":
                        action = r["action"]
                        if action not in by_action:
                            by_action[action] = []
                        by_action[action].append(f"{r['repo']} ({r['template']})")

                for action, repos in by_action.items():
                    f.write(f"\n{action.upper()}:\n")
                    for repo in repos:
                        f.write(f"  - {repo}\n")

                f.write("\n" + "=" * 70 + "\n")
                f.write(f"Total repos:      {self.stats['total']}\n")
                f.write(f"Will update:      {self.stats['updated']}\n")
                f.write(f"Will create:      {self.stats['created']}\n")
                f.write(f"Will rename:      {self.stats['renamed']}\n")
                f.write(f"Will skip:        {self.stats['skipped']}\n")

            console.print()
            console.print(
                Panel.fit(
                    f"[green]📝 Dry-run plan saved[/green]\n\n"
                    f"[cyan]File:[/cyan] {plan_file.absolute()}\n"
                    f"[cyan]Format:[/cyan] {output_format.upper()}\n"
                    f"[cyan]Actions:[/cyan] {len([r for r in self.results if r['status'] == 'success'])} planned",
                    title="Dry-Run Report",
                    border_style="green",
                )
            )

        # JSON format
        elif output_format == "json":
            import json as json_lib

            plan_file = Path(output_file) if output_file else Path("dry_run_plan.json")
            output_data = {
                "summary": self.stats,
                "results": self.results,
            }
            with open(plan_file, "w") as f:
                json_lib.dump(output_data, f, indent=2)

            console.print()
            console.print(
                Panel.fit(
                    f"[green]📝 Dry-run plan saved[/green]\n\n"
                    f"[cyan]File:[/cyan] {plan_file.absolute()}\n"
                    f"[cyan]Format:[/cyan] JSON\n"
                    f"[cyan]Repos:[/cyan] {len(self.results)} analyzed",
                    title="Dry-Run Report",
                    border_style="green",
                )
            )

        # CSV format
        elif output_format == "csv":
            import csv

            plan_file = Path(output_file) if output_file else Path("dry_run_plan.csv")
            with open(plan_file, "w", newline="") as f:
                writer = csv.DictWriter(
                    f, fieldnames=["repo", "status", "action", "template", "error"]
                )
                writer.writeheader()
                writer.writerows(self.results)

            console.print()
            console.print(
                Panel.fit(
                    f"[green]📝 Dry-run plan saved[/green]\n\n"
                    f"[cyan]File:[/cyan] {plan_file.absolute()}\n"
                    f"[cyan]Format:[/cyan] CSV\n"
                    f"[cyan]Rows:[/cyan] {len(self.results)} repos",
                    title="Dry-Run Report",
                    border_style="green",
                )
            )

    def show_grouped_results(self):
        """Show clean grouped summary of what happened/will happen."""
        if not self.results:
            return

        # Group results by action
        unchanged = [r for r in self.results if r["action"] == "unchanged"]
        will_update = [r for r in self.results if r["action"] == "updated"]
        will_rename = [r for r in self.results if r["action"] == "renamed"]
        will_create = [r for r in self.results if r["action"] == "created"]
        skipped_forks = [r for r in self.results if r["action"] == "fork"]
        skipped_archived = [r for r in self.results if r["action"] == "archived"]
        skipped_other = [
            r
            for r in self.results
            if r["status"] == "skipped"
            and r["action"] not in ["unchanged", "fork", "archived"]
            and r["action"]
            and r["action"].startswith("skip_")
        ]
        failed = [r for r in self.results if r["status"] == "failed"]

        # Build summary lines
        lines = []

        if unchanged:
            lines.append(f"[green]✅ Already correct:[/green] {len(unchanged)} repos")

        if will_update:
            action_word = "Will update" if self.dry_run else "Updated"
            lines.append(
                f"[yellow]📝 {action_word}:[/yellow] {len(will_update)} repos (formatting cleanup)"
            )

        if will_rename:
            action_word = "Will rename" if self.dry_run else "Renamed"
            lines.append(
                f"[yellow]🔄 {action_word}:[/yellow] {len(will_rename)} repos (LICENSE → LICENSE.md)"
            )

        if will_create:
            action_word = "Will create" if self.dry_run else "Created"
            lines.append(f"[cyan]➕ {action_word}:[/cyan] {len(will_create)} repos")

        # Combine skipped categories
        total_skipped = len(skipped_forks) + len(skipped_archived) + len(skipped_other)
        if total_skipped > 0:
            skip_details = []
            if skipped_forks:
                skip_details.append(f"{len(skipped_forks)} forks")
            if skipped_archived:
                skip_details.append(f"{len(skipped_archived)} archived")
            if skipped_other:
                # Extract template types from skip_X actions
                template_types = set()
                for r in skipped_other:
                    if r["action"].startswith("skip_"):
                        template_types.add(r["action"].replace("skip_", ""))
                if template_types:
                    skip_details.append(f"{len(skipped_other)} {'/'.join(template_types).upper()}")

            lines.append(f"[dim]⏭️  Skipped:[/dim] {', '.join(skip_details)}")

        if failed:
            lines.append(f"[red]❌ Failed:[/red] {len(failed)} repos")

        # Show panel only if we have something to show
        if lines:
            console.print(
                Panel.fit(
                    "\n".join(lines),
                    title="Results" if self.dry_run else "Changes Applied",
                    border_style="cyan",
                )
            )

    def print_summary(self):
        """Print summary of operations."""
        table = Table(title="Summary")
        table.add_column("Metric", style="cyan")
        table.add_column("Count", style="green", justify="right")

        table.add_row("Total repos", str(self.stats["total"]))
        table.add_row("Updated", str(self.stats["updated"]))
        table.add_row("Created", str(self.stats["created"]))
        table.add_row("Renamed", str(self.stats["renamed"]))
        if self.stats.get("unchanged", 0) > 0:
            table.add_row("Unchanged", str(self.stats["unchanged"]), style="dim")
        table.add_row("Skipped", str(self.stats["skipped"]))
        if self.stats["forks"] > 0:
            table.add_row("  - Forks", str(self.stats["forks"]))
        if self.stats["archived"] > 0:
            table.add_row("  - Archived", str(self.stats["archived"]))
        table.add_row(
            "Failed",
            str(self.stats["failed"]),
            style="red" if self.stats["failed"] > 0 else "green",
        )
        if self.stats["verified"] > 0:
            table.add_row("Verified", str(self.stats["verified"]))

        console.print("\n")
        console.print(table)

        if self.stats["failed"] > 0:
            console.print("\n[red]Failed repos:[/red]")
            for r in self.results:
                if r["status"] == "failed":
                    console.print(f"  - {r['repo']}: {r.get('error', 'unknown error')}")

    def run(
        self,
        repo_filter: Optional[str] = None,
        pattern: Optional[str] = None,
        resume_from: Optional[str] = None,
        force: bool = False,
        backup_enabled: bool = True,
    ):
        """Run standardization on all repos."""
        # Get repos
        repos = self.get_saf_repos()

        if repo_filter:
            repos = [r for r in repos if repo_filter.lower() in r.lower()]
            console.print(f"[cyan]Filtered to {len(repos)} repos matching '{repo_filter}'[/cyan]\n")

        if pattern:
            import fnmatch

            repos = [r for r in repos if fnmatch.fnmatch(r, pattern)]
            console.print(
                f"[cyan]Filtered to {len(repos)} repos matching pattern '{pattern}'[/cyan]\n"
            )

        # Resume from specific repo
        if resume_from:
            try:
                start_index = repos.index(resume_from)
                repos = repos[start_index:]
                console.print(
                    f"[cyan]Resuming from '{resume_from}' ({len(repos)} repos remaining)[/cyan]\n"
                )
            except ValueError:
                console.print(f"[red]❌ Resume repo '{resume_from}' not found in list[/red]")
                return 1

        self.stats["total"] = len(repos)

        # Layer 2: Bulk confirmation - require confirmation for large batches
        if len(repos) > 10 and not self.dry_run and not force:
            console.print(f"\n[yellow]⚠️  About to update {len(repos)} repositories[/yellow]")
            confirmed = questionary.confirm(
                f"This will modify {len(repos)} repos. Continue?",
                default=False,
            ).ask()

            if not confirmed:
                console.print("[yellow]Cancelled by user[/yellow]")
                return 0

        # Layer 3: Create backup directory if enabled
        backup_dir = None
        if backup_enabled and not self.dry_run:
            backup_dir = Path(settings.backup_dir) / datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_dir.mkdir(parents=True, exist_ok=True)
            console.print(f"[cyan]📦 Backups will be saved to: {backup_dir}[/cyan]\n")
            self.backup_dir = backup_dir

        # Enable quiet mode for bulk operations (>1 repo)
        if len(repos) > 1:
            self.quiet_mode = True

        # Process each repo with progress bar (with Ctrl-C handling)
        try:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task(
                    f"Processing {len(repos)} repositories...", total=len(repos)
                )

                for i, repo in enumerate(repos, 1):
                    progress.update(task, description=f"[{i}/{len(repos)}] {repo}")
                    result = self.process_repo(repo)
                    self.results.append(result)

                    # Only show errors and important changes (not every repo)
                    if result["status"] == "failed":
                        console.print(f"  [red]❌ {repo}: {result['error']}[/red]")
                    elif result["action"] != "unchanged" and result["status"] == "success":
                        if self.dry_run:
                            self.dry_run_plan.append(
                                f"{repo}: {result['action']} ({result['template']})"
                            )

                    progress.advance(task)

                    # Rate limiting delay
                    if i < len(repos) and not self.dry_run:
                        time.sleep(self.delay)

        except KeyboardInterrupt:
            console.print("\n\n[yellow]⚠️  Interrupted by user (Ctrl-C)[/yellow]")
            console.print(
                f"[cyan]Processed {len(self.results)}/{len(repos)} repos before interruption[/cyan]"
            )
            # Continue to show results for what was processed
            pass

        # Show clean grouped results
        console.print()
        self.show_grouped_results()

        # Layer 4: Template distribution (only for large batches)
        if len(repos) > 20:
            self.show_template_distribution()

        # Layer 5: Sanity checks (only for large batches)
        if len(repos) > 20:
            self.show_sanity_warnings()

        # Save dry-run plan (will be set from args in main())
        if self.dry_run:
            self.save_dry_run_plan(
                output_format=getattr(self, "output_format", "txt"),
                output_file=getattr(self, "output_file", None),
            )

        # Print summary
        self.print_summary()

        # Verify if not dry run
        if not self.dry_run:
            self.verify_all(repos)

        return 0 if self.stats["failed"] == 0 else 1

    def show_template_distribution(self):
        """Layer 4: Show template type distribution."""
        # Count by template type
        template_counts = {"cis": 0, "disa": 0, "plain": 0}
        for r in self.results:
            if r.get("template") and r["status"] == "success":
                template_counts[r["template"]] += 1

        if sum(template_counts.values()) == 0:
            return

        table = Table(title="Template Distribution")
        table.add_column("Template Type", style="cyan")
        table.add_column("Count", style="green", justify="right")
        table.add_column("Percentage", style="yellow", justify="right")

        total = sum(template_counts.values())
        for tmpl, count in template_counts.items():
            if count > 0:
                pct = (count / total) * 100
                table.add_row(tmpl.upper(), str(count), f"{pct:.1f}%")

        console.print("\n")
        console.print(table)

    def show_sanity_warnings(self):
        """Layer 5: Show sanity check warnings."""
        warnings = []

        total_processed = len([r for r in self.results if r["status"] != "skipped"])
        if total_processed == 0:
            return

        # Check 1: All same template type (suspicious)
        template_types = {r.get("template") for r in self.results if r.get("template")}
        if len(template_types) == 1 and total_processed > 5:
            warnings.append(
                f"⚠️  All {total_processed} repos detected as same template type ({list(template_types)[0].upper()})"
            )

        # Check 2: Too many creates (>50%)
        creates = self.stats.get("created", 0)
        if creates > 0 and total_processed > 5:
            create_pct = (creates / total_processed) * 100
            if create_pct > 50:
                warnings.append(
                    f"⚠️  {create_pct:.0f}% of repos need LICENSE created (expected <50%)"
                )

        # Check 3: Too many forks (>30%)
        forks = self.stats.get("forks", 0)
        total_checked = self.stats.get("total", 0)
        if forks > 0 and total_checked > 10:
            fork_pct = (forks / total_checked) * 100
            if fork_pct > 30:
                warnings.append(
                    f"⚠️  {fork_pct:.0f}% of repos are forks (might have selected wrong team)"
                )

        if warnings:
            console.print("\n[yellow bold]⚠️  SANITY CHECK WARNINGS:[/yellow bold]")
            for warning in warnings:
                console.print(f"[yellow]{warning}[/yellow]")


def run_campaign(
    campaign_name: str,
    repo: Optional[str],
    all_repos: bool,
    dry_run: bool,
    show_diff: bool,
    org: Optional[str],
    branch: Optional[str],
    base: Optional[str],
    open_pr: bool,
    override_refusals: bool,
    skip_confirm: bool,
) -> int:
    """Plan, show, confirm and optionally apply a campaign. Returns an exit code.

    Planning and applying run through the same code path, so what is reviewed
    is exactly what would be written.
    """
    import difflib

    try:
        campaign = resolve_campaign(campaign_name, Path(settings.campaigns_dir))
    except ValueError as exc:
        console.print(f"[red]❌ {exc}[/red]")
        return 1

    if not (repo or all_repos):
        console.print("[red]❌ --campaign needs either --repo <name> or --all[/red]")
        return 1

    table = (
        campaign["repo_table"]
        if campaign.get("table") is None
        else load_repo_table(campaign["table"])
    )
    entries = table["repos"]

    if repo:
        if repo not in entries:
            console.print(f"[red]❌ {repo!r} is not in this campaign's repo table.[/red]")
            reason = table.get("excluded", {}).get(repo)
            if reason:
                console.print(f"[yellow]It is explicitly excluded: {reason}[/yellow]")
            return 1
        entries = {repo: entries[repo]}

    minder = RepoMinder(dry_run=dry_run, organization=org, skip_forks=False)
    kwargs = minder.campaign_plan_kwargs(campaign)

    mode = "[cyan]DRY RUN[/cyan]" if dry_run else "[red bold]LIVE[/red bold]"
    console.print(f"\nCampaign [bold]{campaign['name']}[/bold] — {mode}\n")
    console.print(f"[dim]  data: {campaign['dir']}[/dim]\n")

    # --- Plan every repo first, so nothing is written before everything is
    # --- known and the user has seen the whole picture.
    plans: Dict[str, Dict] = {}
    contents_by_repo: Dict[str, Dict] = {}
    problems: List[str] = []

    for name, entry in entries.items():
        try:
            contents = minder.fetch_contents(name, entry)
        except ValueError as exc:
            problems.append(f"{name}: {exc}")
            continue
        contents_by_repo[name] = contents
        plans[name] = minder.plan_file_changes(name, entry, contents, **kwargs)

    summary = Table(show_header=True, header_style="bold")
    summary.add_column("Repo", overflow="fold")
    for col in ("LICENSE", "NOTICE", "README", "inspec.yml"):
        summary.add_column(col)
    summary.add_column("Review", justify="center")

    colours = {"create": "green", "update": "yellow", "unchanged": "dim", "skip": "dim"}
    for name, plan in plans.items():
        cells = []
        for kind in ("license", "notice", "readme", "inspec"):
            info = plan.get(kind)
            if not info:
                cells.append("[dim]n/a[/dim]")
                continue
            action = info["action"]
            cells.append(f"[{colours.get(action, 'red')}]{action}[/{colours.get(action, 'red')}]")
            problems.extend(f"{name} [{kind}] {p}" for p in info["problems"])
        flag = "[red]YES[/red]" if entries[name].get("needs_review") else ""
        summary.add_row(name, *cells, flag)

    console.print(summary)

    if show_diff:
        for name, plan in plans.items():
            for kind in ("license", "notice", "readme", "inspec"):
                info = plan.get(kind)
                if not info or not info["new_content"]:
                    continue
                before = contents_by_repo[name].get(kind) or ""
                if before == info["new_content"]:
                    continue
                console.print(f"\n[bold]{name} :: {kind}[/bold]")
                for line in difflib.unified_diff(
                    before.splitlines(), info["new_content"].splitlines(), lineterm="", n=2
                ):
                    style = (
                        "green"
                        if line.startswith("+")
                        else "red" if line.startswith("-") else "dim"
                    )
                    # File content is data, never Rich markup: without
                    # markup=False a Markdown link like [here](url) is parsed
                    # as a style tag and vanishes from the diff.
                    console.print(line, style=style, markup=False, highlight=False, soft_wrap=True)

    if problems:
        console.print("\n[yellow bold]Needs attention[/yellow bold]")
        for problem in problems:
            console.print(f"[yellow]  {problem}[/yellow]")

    review = [n for n in plans if entries[n].get("needs_review")]
    if review:
        console.print(
            f"\n[red bold]{len(review)} repo(s) flagged needs_review -- these will be "
            f"refused.[/red bold]\n[dim]The designation below is what would be written "
            f"into the README, NOTICE and inspec.yml. It is inferred, not confirmed "
            f"against an authoritative source. Confirm it and set needs_review to false "
            f"in the campaign's repo table, or pass --override-refusals to proceed "
            f"anyway.[/dim]"
        )
        for name in review:
            entry = entries[name]
            console.print(f"\n  [bold]{name}[/bold]")
            console.print(f"    would write: [yellow]{entry.get('benchmark', '')}[/yellow]")
            if entry.get("benchmark_date"):
                console.print(f"    dated:       {entry['benchmark_date']}")
            if entry.get("notes"):
                console.print(f"    why unsure:  [dim]{entry['notes']}[/dim]")

    writable = {
        name: plan
        for name, plan in plans.items()
        if any(i["action"] in ("create", "update") for i in plan.values())
    }

    if dry_run:
        console.print(
            f"\n[cyan]Dry run — nothing was written.[/cyan] "
            f"{len(writable)} repo(s) would change."
        )
        return 0

    if not writable:
        console.print("\n[dim]Nothing to change.[/dim]")
        return 0

    # --- Confirm before the first write.
    console.print(
        f"\n[red bold]About to modify {len(writable)} repo(s) on GitHub.[/red bold]\n"
        f"  branch:  {branch or campaign['branch']}\n"
        f"  commits: one per changed file\n"
        f"  PR:      {'yes' if open_pr else 'no'}\n"
        f"  repos:   {', '.join(writable)}"
    )
    if not skip_confirm:
        if not sys.stdin.isatty():
            console.print(
                "\n[red]❌ Refusing to write without confirmation in a "
                "non-interactive session.[/red]\n"
                "Re-run with --dry-run to preview, or --force to skip the prompt."
            )
            return 1
        if not typer.confirm("\nProceed?"):
            console.print("[yellow]Aborted. Nothing was written.[/yellow]")
            return 1

    exit_code = 0
    for name, plan in writable.items():
        console.print(f"\n[bold]{name}[/bold]")
        result = minder.apply_file_changes(
            name,
            entries[name],
            plan,
            campaign,
            branch=branch,
            base_branch=base,
            open_pr=open_pr,
            force=override_refusals,
        )
        status = result["status"]
        tone = {"success": "green", "unchanged": "dim", "refused": "yellow"}.get(status, "red")
        console.print(f"  status: [{tone}]{status}[/{tone}]")
        for reason in result.get("refused", []):
            console.print(f"  [yellow]refused: {reason}[/yellow]")
        if result.get("commits"):
            console.print(f"  commits: {', '.join(result['commits'])}")
        if result.get("pr"):
            console.print(f"  PR: {result['pr']}")
        if status not in ("success", "unchanged"):
            exit_code = 1

    return exit_code


@app.command()
def standardize(
    org: Annotated[
        Optional[str],
        typer.Option("--org", help="GitHub organization (default: from env or 'mitre')"),
    ] = None,
    team: Annotated[
        Optional[str], typer.Option("--team", help="GitHub team (default: from env or 'saf')")
    ] = None,
    repo: Annotated[Optional[str], typer.Option(help="Process single repo (test mode)")] = None,
    pattern: Annotated[
        Optional[str], typer.Option(help="Glob pattern (e.g., '*-stig-baseline')")
    ] = None,
    skip: Annotated[Optional[List[str]], typer.Option(help="Skip template types")] = None,
    skip_archived: Annotated[bool, typer.Option(help="Skip archived repositories")] = False,
    resume_from: Annotated[Optional[str], typer.Option(help="Resume from specific repo")] = None,
    delay: Annotated[float, typer.Option(help="Delay between repos (seconds)")] = 0.5,
    dry_run: Annotated[bool, typer.Option(help="Preview changes without applying")] = False,
    verify_only: Annotated[bool, typer.Option(help="Only verify LICENSE.md exists")] = False,
    repo_filter: Annotated[Optional[str], typer.Option(help="Filter repos by substring")] = None,
    output_format: Annotated[str, typer.Option(help="Dry-run output format")] = "txt",
    output: Annotated[Optional[str], typer.Option("-o", help="Custom output filename")] = None,
    interactive: Annotated[
        bool, typer.Option("--interactive", "-i", help="Interactive mode with prompts")
    ] = False,
    no_interactive: Annotated[
        bool, typer.Option("--no-interactive", help="Disable interactive prompts (for CI)")
    ] = False,
    force: Annotated[bool, typer.Option("--force", help="Skip confirmation prompts")] = False,
    backup: Annotated[
        bool, typer.Option("--backup", help="Backup original LICENSE files before update")
    ] = True,
    no_color: Annotated[bool, typer.Option("--no-color", help="Disable colored output")] = False,
    ai_assisted: Annotated[
        bool,
        typer.Option(
            "--ai-assisted/--no-ai-assisted",
            help="Include AI-assisted development disclosure (default: enabled)",
        ),
    ] = True,
    campaign: Annotated[
        Optional[str],
        typer.Option(
            "--campaign",
            help="Run a multi-file campaign (LICENSE+NOTICE+README+inspec.yml) "
            "instead of LICENSE-only standardization",
        ),
    ] = None,
    all_repos: Annotated[
        bool, typer.Option("--all", help="With --campaign: every repo in the campaign table")
    ] = False,
    diff: Annotated[
        bool, typer.Option("--diff", help="With --campaign: unified diff of every planned change")
    ] = False,
    branch: Annotated[
        Optional[str], typer.Option("--branch", help="With --campaign: branch name to create")
    ] = None,
    base: Annotated[
        Optional[str],
        typer.Option("--base", help="With --campaign: base branch (default: repo default)"),
    ] = None,
    no_pr: Annotated[
        bool, typer.Option("--no-pr", help="With --campaign: commit to the branch but open no PR")
    ] = False,
    override_refusals: Annotated[
        bool,
        typer.Option(
            "--override-refusals",
            help="With --campaign: proceed despite a missing patch anchor or an "
            "unconfirmed benchmark designation. Does NOT allow writing to a "
            "default branch.",
        ),
    ] = False,
):
    """Standardize LICENSE files, or run a multi-file campaign with --campaign."""
    # Set NO_COLOR if requested
    if no_color:
        import os

        os.environ["NO_COLOR"] = "1"

    # A campaign is a different job from LICENSE-only standardization, so it
    # dispatches before the LICENSE target validation below.
    if campaign:
        raise typer.Exit(
            run_campaign(
                campaign_name=campaign,
                repo=repo,
                all_repos=all_repos,
                dry_run=dry_run,
                show_diff=diff,
                org=org,
                branch=branch,
                base=base,
                open_pr=not no_pr,
                override_refusals=override_refusals,
                skip_confirm=force,
            )
        )

    # Layer 1: Command Validation - Must specify target
    if not (repo or pattern or repo_filter or verify_only or interactive):
        console.print("[red]❌ No target specified![/red]")
        console.print(
            "Use one of: --repo, --pattern, --repo-filter, --verify-only, or --interactive"
        )
        console.print("Run with --help for usage information")
        raise typer.Exit(1)
    # Interactive mode (only if not explicitly disabled)
    if interactive and not no_interactive:
        console.print("\n")
        console.print(
            Panel.fit(
                "[bold cyan]MITRE License Standardizer[/bold cyan]\n" "[dim]Interactive Mode[/dim]",
                border_style="cyan",
            )
        )
        console.print()

        try:
            # Step 1: Choose action
            action = questionary.select(
                "What would you like to do?",
                choices=[
                    "Analyze single repo (check compliance)",
                    "Verify all repos (find missing licenses)",
                    "Update repos by pattern",
                    "Update all SAF repos",
                ],
            ).ask()

            if not action:
                raise KeyboardInterrupt

            # Step 2: Get target based on action
            if action == "Analyze single repo (check compliance)":
                repo = questionary.text("Enter repo name:").ask()
                if repo is None:
                    raise KeyboardInterrupt

                console.print()
                console.print(Panel.fit("[cyan]Analyzing...[/cyan]", border_style="cyan"))

                # Force dry-run for analysis
                dry_run = True

            elif action == "Verify all repos (find missing licenses)":
                # Verification is always read-only, no other questions needed
                verify_only = True
                console.print()
                console.print(Panel.fit("[cyan]Verifying all repos...[/cyan]", border_style="cyan"))

            elif action == "Update repos by pattern":
                pattern = questionary.text("Enter pattern (e.g., '*-stig-baseline', 'saf*'):").ask()
                if pattern is None:
                    raise KeyboardInterrupt

                console.print()

                # Ask if preview or apply
                mode = questionary.select(
                    "How would you like to proceed?",
                    choices=["Preview changes (dry-run)", "Apply changes now"],
                ).ask()
                if mode is None:
                    raise KeyboardInterrupt

                dry_run = mode == "Preview changes (dry-run)"

                # Ask about filters
                skip_archived = questionary.confirm("Skip archived repos?", default=True).ask()
                if skip_archived is None:
                    raise KeyboardInterrupt

            elif action == "Update all SAF repos":
                console.print()
                console.print("[yellow]⚠️  This will process all 243 SAF repos[/yellow]")

                confirmed = questionary.confirm("Are you sure?", default=False).ask()
                if not confirmed:
                    raise KeyboardInterrupt

                # Force dry-run for safety
                dry_run = True
                console.print(
                    "[cyan]Running in dry-run mode for safety (use --force to apply)[/cyan]"
                )

            console.print()
            console.print(Panel.fit("[green]✓ Starting...[/green]", border_style="green"))
            console.print()

        except KeyboardInterrupt:
            console.print("\n\n[yellow]⚠️  Cancelled by user[/yellow]")
            raise typer.Exit(0) from None

    # Verify Jinja2 templates exist
    required_templates = ["base.j2", "cis.j2", "disa.j2", "plain.j2"]
    for tmpl in required_templates:
        if not (TEMPLATES_DIR / tmpl).exists():
            console.print(f"[red]❌ Template not found: {TEMPLATES_DIR / tmpl}[/red]")
            raise typer.Exit(1)

    # Validate output format
    if output_format not in ["txt", "json", "csv"]:
        console.print(f"[red]❌ Invalid output format: {output_format}[/red]")
        raise typer.Exit(1)

    # Run standardization
    standardizer = RepoMinder(
        organization=org,  # Uses settings default if None
        team=team,  # Uses settings default if None
        dry_run=dry_run or verify_only,
        skip_templates=skip or [],
        skip_archived=skip_archived,
        delay=delay,
        ai_assisted=ai_assisted,
    )
    standardizer.output_format = output_format
    standardizer.output_file = output

    # Single repo test mode (show friendly analysis)
    if repo:
        console.print(f"[cyan]Analyzing '{repo}'...[/cyan]\n")
        result = standardizer.process_repo(repo)
        standardizer.results.append(result)
        standardizer.stats["total"] = 1

        # Show friendly message for single repo
        console.print()
        if result["action"] == "unchanged":
            console.print(
                Panel.fit(
                    f"[green]✅ LICENSE is correct[/green]\n\n"
                    f"[cyan]Template:[/cyan] {result['template'].upper()}\n"
                    f"[cyan]Status:[/cyan] No changes needed",
                    title=f"✓ {repo}",
                    border_style="green",
                )
            )
        elif result["status"] == "success":
            console.print(
                Panel.fit(
                    f"[yellow]⚠️  LICENSE needs update[/yellow]\n\n"
                    f"[cyan]Template:[/cyan] {result['template'].upper()}\n"
                    f"[cyan]Action:[/cyan] {result['action']}\n"
                    f"[cyan]Change:[/cyan] {'Formatting cleanup' if result['action'] == 'updated' else result['action'].title()}",
                    title=f"⚠️  {repo}",
                    border_style="yellow",
                )
            )
        elif result["status"] == "skipped":
            console.print(
                Panel.fit(f"[dim]Skipped: {result['action']}[/dim]", title=repo, border_style="dim")
            )
        else:
            console.print(
                Panel.fit(
                    f"[red]❌ Error: {result.get('error', 'Unknown')}[/red]",
                    title=repo,
                    border_style="red",
                )
            )

        # Also show summary table
        console.print()
        standardizer.print_summary()
        if not dry_run:
            standardizer.verify_all([repo])
        raise typer.Exit(0 if result["status"] == "success" else 1)

    if verify_only:
        repos = standardizer.get_saf_repos()
        if repo_filter:
            repos = [r for r in repos if repo_filter.lower() in r.lower()]
        if pattern:
            import fnmatch

            repos = [r for r in repos if fnmatch.fnmatch(r, pattern)]
        standardizer.stats["total"] = len(repos)
        standardizer.verify_all(repos)
        raise typer.Exit(0) from None

    exit_code = standardizer.run(
        repo_filter=repo_filter,
        pattern=pattern,
        resume_from=resume_from,
        force=force,
        backup_enabled=backup,
    )
    raise typer.Exit(exit_code)


def main():
    """Entry point for script execution."""
    app()


if __name__ == "__main__":
    app()

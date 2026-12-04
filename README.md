# Repo Minder

Repository file standardization and compliance tool for GitHub organizations.

Developed by MITRE for managing 240+ Security Automation Framework repositories,
but designed to work with any GitHub organization and team.

## Features

- **Auto-detection**: Identifies CIS, DISA, or plain license templates
- **Multi-file**: Manages LICENSE and NOTICE from templates; patches README and
  `inspec.yml` claim text in place via idempotent anchored rules
- **Batch processing**: Updates 240+ repos efficiently
- **Fork-aware**: Automatically skips forked repositories
- **Rate limiting**: Built-in delays to respect GitHub API limits
- **Resume capability**: Continue from where you left off if interrupted
- **Pattern matching**: Process specific repo subsets
- **Dry-run mode**: Preview changes before applying
- **Verification**: Double-checks all changes after completion

## Quick Start

```bash
# Install the tool
pip install mitre-repo-minder

# Configure for your organization
export REPO_MINDER_ORGANIZATION=your-org
export REPO_MINDER_TEAM=your-team

# Or use with uv (development)
uv sync
uv run python repo_minder.py --org your-org --team your-team --repo test-repo --dry-run

# Test on single repo (dry-run)
repo-minder --repo test-repo --dry-run

# Process repos matching pattern
repo-minder --pattern '*-baseline' --skip cis

# Interactive mode (prompts for all options)
repo-minder --interactive
```

## Configuration

Repo Minder uses **Pydantic Settings** for type-safe configuration with multiple sources.

### Configuration Priority

Settings are loaded in this order (highest priority first):
1. **CLI flags** (`--org your-org`, `--team your-team`)
2. **Environment variables** (`REPO_MINDER_ORGANIZATION=your-org`)
3. **.env file** (see `.env.example`)
4. **Built-in defaults** (mitre/saf)

### Environment Variables

Copy `.env.example` to `.env` and customize:

```bash
# GitHub Settings
REPO_MINDER_ORGANIZATION=your-org   # GitHub org (e.g., mitre, ansible-lockdown)
REPO_MINDER_TEAM=your-team          # Team name (e.g., saf, developers)

# Performance
REPO_MINDER_DELAY=0.5               # API rate limit delay (0.0-5.0 seconds)
REPO_MINDER_MAX_WORKERS=20          # Parallel workers (1-50)

# Paths
REPO_MINDER_BACKUP_DIR=backups      # Backup location
REPO_MINDER_TEMPLATES_DIR=templates # Template location

# Template Variables (customize for your organization)
REPO_MINDER_CASE_NUMBER=18-3678                      # Release case number
REPO_MINDER_COPYRIGHT_ORG=Your Organization          # Copyright holder
REPO_MINDER_COPYRIGHT_YEAR=2025                      # Copyright year
REPO_MINDER_ORG_OFFICE=Legal Department               # Contact office/dept
REPO_MINDER_ORG_ADDRESS=123 Main St, City, ST 12345  # Mailing address
REPO_MINDER_ORG_PHONE=(555) 123-4567                 # Phone number

# Behavior
REPO_MINDER_SKIP_ARCHIVED=false     # Skip archived repos
REPO_MINDER_SKIP_FORKS=true         # Skip forks (recommended)
REPO_MINDER_AI_ASSISTED=true        # AI-assisted development disclosure (default: on)

# Logging
REPO_MINDER_LOG_LEVEL=INFO          # DEBUG, INFO, WARNING, ERROR
```

### CLI Flag Overrides

All settings can be overridden via CLI flags:

```bash
# Use different org/team
repo-minder --org ansible-lockdown --team developers --verify-only

# Adjust performance
repo-minder --delay 1.0 --pattern '*baseline'

# Custom copyright settings for your organization
REPO_MINDER_CASE_NUMBER=20-1234 \
REPO_MINDER_COPYRIGHT_ORG="Your Company Name" \
repo-minder --repo test-repo
```

### Validation

Settings are validated at startup:
- `delay` must be between 0.0 and 5.0 seconds
- `max_workers` must be between 1 and 50
- Invalid values will show helpful error messages

## Usage

```
repo-minder [OPTIONS]

Options:
  --repo REPO                  Process single repo (test mode)
  --pattern PATTERN            Process repos matching glob pattern
  --skip {cis,disa,plain}      Skip specific template types (repeatable)
  --skip-archived              Skip archived repositories
  --resume-from REPO           Resume from specific repo
  --delay SECONDS              Delay between repos (default: 0.5)
  --dry-run                    Preview changes without applying
  --verify-only                Only verify LICENSE.md exists
  --repo-filter TEXT           Filter repos by substring
  --output-format {txt,json,csv}  Dry-run output format (default: txt)
  -o, --output FILE            Custom output filename for dry-run plan
```

## License Templates

### CIS Template
Used for CIS Benchmark baseline and hardening repositories.

**Pattern:** `*-cis-baseline`, `*-cis-hardening`

**Third-party section:**
```
**CIS Benchmarks.** CIS Benchmarks are published under a Creative Commons
Attribution-NonCommercial-ShareAlike 4.0 International Public License found
[here](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode). Please
visit www.cisecurity.org for full terms of use.
```

### DISA Template
Used for DISA STIG and SRG baseline repositories.

**Pattern:** `*-stig-baseline`, `*-srg-baseline`

**Third-party section:**
```
DISA STIGs. Please visit https://cyber.mil/stigs/downloads for full
terms of use.
```

### Plain Template
Used for all other repositories (tools, utilities, libraries).

**Pattern:** Everything else

**Third-party section:** None

### AI-Assisted Disclosure

**Enabled by default.** All templates include an additional disclosure
paragraph in the Notice section:

```
Some files in this codebase were generated by generative AI, under the
direction and review of The MITRE Corporation employees, for the purpose of
development efficiency. All AI-generated code functionality was validated
by standard quality and assurance testing.
```

This applies to all template types (CIS, DISA, and Plain). To omit it — for a
repository developed without AI assistance — pass `--no-ai-assisted` or set
`REPO_MINDER_AI_ASSISTED=false`.

## Detection Logic

The script uses intelligent pattern matching to determine the correct
license template:

1. **Check if fork** → Skip (preserve upstream license)
2. **Check if archived** → Skip if `--skip-archived`
3. **Detect template type:**
   - CIS: Has "cis" + ("baseline" OR "hardening"), not a tool/demo/sample
   - DISA: Has "-stig-baseline" OR "-srg-baseline", not stigready
   - Plain: Everything else
4. **Apply template** → Create or update LICENSE.md
5. **Clean up** → Delete old LICENSE file if renamed
6. **Verify** → Confirm LICENSE.md exists

## Examples

### Update all SAF repos (skip CIS baselines already updated)
```bash
uv run python standardize_licenses.py --skip cis
```

### Process only STIG baselines with verification
```bash
uv run python standardize_licenses.py --pattern '*-stig-baseline' --dry-run --output-format json
# Review dry_run_plan.json
uv run python standardize_licenses.py --pattern '*-stig-baseline'
```

### Fix a specific repo
```bash
uv run python standardize_licenses.py --repo heimdall2
```

### Resume after network failure
```bash
uv run python standardize_licenses.py --resume-from nginx-baseline
```

## How It Works

### Step 1: Get Repository List
```bash
gh api orgs/{organization}/teams/{team}/repos --paginate
```

### Step 2: For Each Repo
1. Check for LICENSE or LICENSE.md
2. Read content if exists
3. Detect correct template (CIS/DISA/Plain)
4. Update to cleaned, 80-char formatted LICENSE.md
5. Delete old LICENSE if renamed
6. Add delay (rate limiting)

### Step 3: Verification
1. Check all repos have LICENSE.md
2. Report any missing or failed updates

## Statistics

Example output:
```
======================================================================
SUMMARY
======================================================================
Total repos:      243
Updated:          89
Created:          12
Renamed:          47
Skipped:          95
  - Forks:        23
  - Archived:     15
Failed:           0
Verified:         148
```

## Requirements

- Python 3.8+
- uv (https://docs.astral.sh/uv/)
- GitHub CLI (`gh`) authenticated
- Access to MITRE org and SAF team

## Installation

```bash
# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone and setup
git clone https://github.com/mitre/license-standardizer
cd license-standardizer

# Install dependencies (creates .venv and installs packages)
uv sync --dev

# Run the tool
uv run python standardize_licenses.py --help
```

## Development

```bash
# Run tests
uv run pytest tests/ -v

# Run linting
uv run black --check .
uv run ruff check .

# Run security scan
uv run bandit -r standardize_licenses.py -ll

# Add new dependency
uv add <package>

# Add dev dependency
uv add --dev <package>
```

## Contributing

This tool was created to standardize LICENSE files across MITRE's 240+
Security Automation Framework repositories. Improvements welcome!

## License

Copyright © 2025 The MITRE Corporation.

Licensed under the Apache License 2.0.

Approved for Public Release; Distribution Unlimited. Case Number 18-3678.

## Authors

- MITRE SAF Team <saf@mitre.org>

## Acknowledgments

Developed to maintain consistency across MITRE's open-source security
automation tools including SAF CLI, Heimdall, Vulcan, and 240+ InSpec
compliance baselines.

## Technology

- **uv**: Modern Python package manager (10-100x faster than pip)
- **Jinja2**: Template engine with inheritance (base + child templates)
- **GitHub CLI**: API access for repository operations
- **pytest**: 43 comprehensive tests (unit + functional + integration)

## Campaigns

A *campaign* is a repeatable, reviewed edit across a set of repositories,
covering LICENSE, NOTICE, README and `inspec.yml`.

**A campaign is data, not code.** The text to write, the repos to write it to,
and the decisions behind both live in a campaign directory *outside* this tool.
That keeps repo-minder reusable by any organisation, and keeps one
organisation's business decisions out of a public, general-purpose repository.
`/campaigns/` is gitignored for exactly this reason.

### Campaign layout

```
<campaign-dir>/
  campaign.json    # rules, replacement text, vars, branch, commit messages, PR text
  notice.j2        # the campaign's NOTICE template; may extend templates/notice.j2
  repos.json       # the repos to act on, and why others are excluded
```

`campaign.json` declares its patch rules as data:

```json
{
  "name": "example-campaign",
  "repos": "repos.json",
  "license_template": "plain",
  "notice_template": "notice.j2",
  "branch": "chore/example-campaign",
  "commit_messages": {"readme": "docs(readme): ..."},
  "vars": {"docs_url": "https://example.test/docs"},
  "readme_rule_sets": {
    "simple": [{
      "name": "readme_claim",
      "pattern": "^Widget profile that verifies\\b.*?{PARA_END}",
      "replacement": "Widget profile mapped to [{{ benchmark }}]({{ docs_url }}).",
      "applied_pattern": "mapped to",
      "flags": ["MULTILINE", "DOTALL"]
    }]
  }
}
```

`{PARA_END}` expands to the end-of-paragraph lookahead (blank line, heading, or
EOF), so campaigns don't hand-copy it and a paragraph match can never swallow
the section after it. Rules are compiled at load time, so a bad flag or regex
fails immediately rather than part-way through a run.

`license_template` names a *durable* template category shipped with the tool
(`cis`/`disa`/`plain`); `notice_template` is the campaign's own file.

### Per-file strategy

| File | Strategy | Why |
|---|---|---|
| `LICENSE.md` | whole-file render from a durable template | there is a canonical text to converge on |
| `NOTICE.md` | whole-file render from the campaign template | many repos have none, and existing ones are mutually inconsistent |
| `README.md` | in-place anchored patch | every README is hand-written; only the claim text may change |
| `inspec.yml` | in-place `summary:` patch | the summary is published into result metadata |

Rules are idempotent: the search pattern is tried *before* the already-applied
pattern, so a partially-edited file still gets its remaining edit, and a clean
rerun is a no-op. A rule whose anchor is missing is reported, never silently
skipped.

### Running a campaign

`--campaign` takes a path, or a bare name resolved under
`REPO_MINDER_CAMPAIGNS_DIR`. Commands are on one line: a backslash
continuation easily picks up a trailing space when pasted, which makes the
shell escape the space instead of the newline.

```bash
# Preview one repo with a full unified diff. Writes nothing.
uv run python repo_minder.py --campaign ./campaigns/my-campaign --repo some-repo --dry-run --diff

# Preview the whole table
uv run python repo_minder.py --campaign ./campaigns/my-campaign --all --dry-run

# Apply to one repo (prompts y/n first)
uv run python repo_minder.py --campaign ./campaigns/my-campaign --repo some-repo
```

Planning and applying share one code path, so what you review in `--dry-run`
is exactly what gets written.

**Safety behaviour**

- Without `--dry-run`, every repo is planned and displayed *first*, then a
  single y/n prompt names the branch, the repos and whether PRs will open.
  Nothing is written before you answer.
- A non-interactive session cannot answer the prompt, so the run refuses
  rather than proceeding. Use `--dry-run`, or `--force` to skip it knowingly.
- Commits never land on a repo's default branch. A branch is created, each
  changed file is its own commit, and a PR is opened.
- A repo is refused before any write when a rule's anchor was not found, or
  its table entry is flagged `needs_review`.

`--force` and `--override-refusals` are deliberately **separate**. `--force`
only skips the confirmation prompt (its pre-existing meaning in this tool);
`--override-refusals` disables the anchor and review gates. Overloading one
flag would let a prompt-skip silently switch off the safety gates. Neither
permits writing to a default branch.

### Templates are not hard-wrapped

Rendered LICENSE and NOTICE paragraphs are single lines. These templates are
written wholesale over existing files, and wrapping at a width that differs
even slightly from the deployed one reflows untouched paragraphs and buries
the real change in cosmetic churn. Tests assert that no rendered paragraph is
hard-wrapped.

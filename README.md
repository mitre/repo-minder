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
CIS Benchmarks. Please visit www.cisecurity.org for full terms of use.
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

## CIS Claim-Softening Campaign

A capability for walking back over-strong "validates against the CIS Benchmark"
claims across the MITRE CIS InSpec profiles, and for adding the CIS
non-endorsement and AI-assisted-development clauses to each repo's NOTICE.

Four claim surfaces are managed per repo:

| File | Strategy | Why |
|---|---|---|
| `LICENSE.md` | whole-file render from `templates/cis.j2` | 20 of 23 repos are already byte-identical, so regeneration also fixes the legacy outliers |

**Templates are not hard-wrapped.** Paragraphs are single lines. Because these
templates are written wholesale over existing files, wrapping at a width that
differs even slightly from the deployed one reflows untouched paragraphs and
buries the real change in cosmetic churn. Tests assert that rendered LICENSE
and NOTICE output contains no hard-wrapped paragraph.

Unwrapping the LICENSE family is a one-time normalisation: the first run shows
a whole-file diff, and every run after that shows no LICENSE change. It applies
to the `disa` and `plain` templates too, so it affects any repo-minder-managed
repo the next time its LICENSE is standardised — not just the CIS profiles.
| `NOTICE.md` | whole-file render from `campaigns/cis-claim-language/notice.j2` | 18 repos have none, and the 5 that exist are all mutually different |
| `README.md` | in-place anchored patch | every README is hand-written and unique; only the claim text may change |
| `inspec.yml` | in-place `summary:` patch | the summary is published into Heimdall result metadata |

### README families

The fleet's READMEs come in incompatible shapes, so each gets its own anchor set
(`README_RULE_SETS` in `repo_minder.py`):

- **`a`** — one `InSpec profile to validate ... against CIS ...` paragraph.
- **`a_plus`** — Family A, plus an *"Automated Compliance Validation Profile"*
  heading and an *"automates the validation of"* sentence.
- **`b`** — the newer SAF template, where the claim is spread across the opening
  block and (in one repo) an ATO-decision sentence.
- **`overlay_sample`** — describes what the *baseline* profile does.

Every rule is idempotent: `pattern` is tried first so a partially-patched file
still gets its remaining claim fixed, and `applied_pattern` makes a clean rerun
a no-op. A rule whose anchor is missing is reported, never silently skipped.

### Per-repo data

`campaigns/cis-claim-language/repos.json` holds the reviewed benchmark designation for each
repo, plus an audited `excluded` list explaining every repo deliberately left
out. The designation is reviewed data, **not** parsed out of the existing README:
it appears in about eight different positions and formats across the fleet, and
several current claims are wrong or garbled. Entries flagged `needs_review`
have an inferred designation that must be confirmed by a human first.

### Running a campaign

Everything goes through the one `repo-minder` entry point. `--dry-run`
previews; without it you get a y/n confirmation before anything is written.

Commands are deliberately on one line each. A `\` continuation picks up a
trailing space surprisingly easily when pasted into a terminal, and the shell
then escapes the space instead of the newline — the second line runs as its own
command and you get `unexpected extra argument ( )`.

```bash
# Preview one repo, with a full unified diff of every planned change
uv run python repo_minder.py --campaign cis-claim-language --repo aws-foundations-cis-baseline --dry-run --diff

# Preview the whole fleet
uv run python repo_minder.py --campaign cis-claim-language --all --dry-run

# Apply to one repo (prompts y/n first)
uv run python repo_minder.py --campaign cis-claim-language --repo aws-foundations-cis-baseline
```

Planning and applying run through the same code path, so what you review in
`--dry-run` is exactly what gets written — there is no separate preview tool
that could drift from the writer.

**Safety behaviour**

- Without `--dry-run`, every repo is planned and displayed *first*, then a
  single y/n prompt names the branch, the repos and whether PRs will open.
  Nothing is written before you answer.
- In a non-interactive session the prompt cannot be answered, so the run
  refuses rather than proceeding. Use `--dry-run`, or `--force` to skip the
  prompt deliberately.
- Commits never land on a repo's default branch. A branch is created, each
  changed file is its own commit, and a PR is opened.
- A repo is refused before any write when a patch rule's anchor was not found
  or its benchmark designation is still flagged `needs_review`.

`--force` and `--override-refusals` are deliberately **separate**. `--force`
only skips the confirmation prompt (its pre-existing meaning in this tool);
`--override-refusals` is what disables the anchor and `needs_review` gates.
Overloading one flag would let a prompt-skip silently switch off the safety
gates. Neither permits writing to a default branch.

### Writing another campaign

`plan_file_changes()` takes the LICENSE/NOTICE template names and the patch
rule sets as arguments, and defaults to `plain` templates with no rules, so it
makes no assumptions about CIS. A campaign is a descriptor
(`CIS_CLAIM_LANGUAGE_CAMPAIGN`) holding its directory, table path, template
names, rule sets, branch name, per-file commit messages and PR text — so a
second campaign is new data, not a change to `RepoMinder`.

**Two meanings of "CIS", kept apart deliberately.** `templates/cis.j2` is a
*durable template category* (`cis`/`disa`/`plain`) that long predates this
work and answers "which third-party-content clause does this LICENSE need".
The campaign's own files live under `campaigns/cis-claim-language/` because
their wording is tied to one request and may change. Campaign templates load
under a `campaign/` prefix, so a campaign file can share a name with a durable
one and even `extend` it — this campaign's `notice.j2` extends
`templates/notice.j2`. A test asserts `templates/` contains only the durable
set, so campaign artifacts cannot drift back in.

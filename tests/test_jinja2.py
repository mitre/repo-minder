"""Tests for Jinja2 template rendering."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from repo_minder import HAS_JINJA2, TEMPLATE_VARS, TEMPLATES_DIR

# Skip tests if Jinja2 not available
pytestmark = pytest.mark.skipif(not HAS_JINJA2, reason="Jinja2 not installed")


class TestJinja2Templates:
    """Test Jinja2 template rendering."""

    def test_jinja_templates_exist(self):
        """Test that all Jinja2 templates exist."""
        required = ["base.j2", "cis.j2", "disa.j2", "plain.j2"]
        for tmpl in required:
            assert (TEMPLATES_DIR / tmpl).exists(), f"{tmpl} should exist"

    def test_renders_cis_template(self, jinja_env):
        """Test rendering CIS template with Jinja2."""
        template = jinja_env.get_template("cis.j2")
        rendered = template.render(**TEMPLATE_VARS)

        assert "CIS Benchmarks" in rendered
        assert "www.cisecurity.org" in rendered
        assert "## Third-Party Content" in rendered
        assert (
            f"© {TEMPLATE_VARS['year']}" in rendered
            or f"Copyright © {TEMPLATE_VARS['year']}" in rendered
        )

    def test_renders_disa_template(self, jinja_env):
        """Test rendering DISA template with Jinja2."""
        template = jinja_env.get_template("disa.j2")
        rendered = template.render(**TEMPLATE_VARS)

        assert "DISA STIGs" in rendered or "DISA IASE" in rendered
        assert "cyber.mil/stigs" in rendered
        assert "## Third-Party Content" in rendered
        assert f"Case Number {TEMPLATE_VARS['case_number']}" in rendered

    def test_renders_plain_template(self, jinja_env):
        """Test rendering plain template with Jinja2."""
        template = jinja_env.get_template("plain.j2")
        rendered = template.render(**TEMPLATE_VARS)

        assert "CIS Benchmarks" not in rendered
        assert "DISA STIGs" not in rendered
        assert "## Third-Party Content" not in rendered
        assert "Apache License, Version 2.0" in rendered

    def test_template_variables_substituted(self, jinja_env):
        """Test that template variables are properly substituted."""
        template = jinja_env.get_template("plain.j2")
        rendered = template.render(year=2025, case_number="TEST-123")

        assert "© 2025" in rendered or "Copyright © 2025" in rendered
        assert "Case Number TEST-123" in rendered

    def test_rendered_templates_are_not_hard_wrapped(self, jinja_env):
        """Paragraphs must be single lines, not wrapped to a fixed width.

        Replaces an earlier 80-char width assertion. Hard-wrapping was dropped
        deliberately: the templates are rewritten wholesale onto existing
        files, and wrapping at a width that differs even slightly from the
        deployed one reflows untouched paragraphs, burying the real change in
        cosmetic churn. Indented lines are code blocks, and list items are
        each a single line, so neither is a wrapped paragraph.
        """
        for template_name in ["cis.j2", "disa.j2", "plain.j2"]:
            template = jinja_env.get_template(template_name)
            rendered = template.render(**TEMPLATE_VARS)

            for block in rendered.split("\n\n"):
                block = block.strip("\n")
                if not block.strip() or block.startswith("    "):
                    continue  # blank, or an indented code block
                lines = [ln for ln in block.split("\n") if ln.strip()]
                if len(lines) <= 1:
                    continue
                # Several lines in one block is only legitimate for a list.
                assert all(
                    ln.lstrip().startswith(("-", "*", "#")) for ln in lines
                ), f"{template_name} has a hard-wrapped paragraph:\n{block}"


class TestTemplateEquivalence:
    """Test that Jinja2 templates match static templates."""

    def test_jinja_cis_matches_static_cis(self, jinja_env, cis_template):
        """Test that Jinja2 CIS template matches static CIS template."""
        template = jinja_env.get_template("cis.j2")
        rendered = template.render(**TEMPLATE_VARS)

        # Both should have same key content
        assert "CIS Benchmarks" in rendered
        assert "CIS Benchmarks" in cis_template
        assert "www.cisecurity.org" in rendered
        assert "www.cisecurity.org" in cis_template

    def test_jinja_disa_matches_static_disa(self, jinja_env, disa_template):
        """Test that Jinja2 DISA template matches static DISA template."""
        template = jinja_env.get_template("disa.j2")
        rendered = template.render(**TEMPLATE_VARS)

        # Both should have same key content
        assert "DISA STIGs" in rendered or "DISA IASE" in rendered
        assert "DISA STIGs" in disa_template or "DISA IASE" in disa_template

    def test_jinja_plain_matches_static_plain(self, jinja_env, plain_template):
        """Test that Jinja2 plain template matches static plain template."""
        template = jinja_env.get_template("plain.j2")
        rendered = template.render(**TEMPLATE_VARS)

        # Both should NOT have third-party content
        assert "## Third-Party Content" not in rendered
        assert "## Third-Party Content" not in plain_template

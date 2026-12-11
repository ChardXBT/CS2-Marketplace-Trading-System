"""Static inventory of public workflow endpoints for the egress allowlist."""

from pathlib import Path
import re
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
MONITOR_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "monitor.yml"
URL_HOST_RE = re.compile(r"https?://([^/\s\"'`<>)\]}]+)", re.IGNORECASE)
DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])((?:[a-z0-9-]+\.)+[a-z]{2,})(?![A-Za-z0-9_.-])",
    re.IGNORECASE,
)


def strip_host(host):
    """Normalize one host-like token extracted from workflow or shell text."""
    return host.strip().strip(".,;:).]}\"'").lower()


def extract_url_hosts(text):
    """Extract literal HTTP(S) URL hosts, deduplicated and normalized."""
    return {strip_host(match.group(1)) for match in URL_HOST_RE.finditer(text)}


def extract_shell_fallback_hosts(text):
    """Extract network fallback host names embedded in the bootstrap script.

    The script sometimes names apt hosts as arguments rather than inside URLs,
    so this intentionally scans shell words rather than URL literals only.
    """
    hosts = set()
    for line in text.splitlines():
        code = line.split("#", 1)[0]
        # Host names that are not URL literals in this bootstrap are carried as
        # pin_host arguments, resolver pins, or the apt-host fallback loop.
        # Restricting the scan to those shell contexts avoids treating Python
        # attributes (json.load) and apt file names (sources.list) as hosts.
        if not (
            "pin_host" in code
            or "--resolve" in code
            or re.search(r"^\s*for\s+\w+\s+in\b", code)
        ):
            continue
        for match in DOMAIN_RE.finditer(code):
            hosts.add(strip_host(match.group(1)))
    return hosts


def extract_documented_allowlist(monitor_text):
    """Extract the comma-separated intended allowlist documented in monitor.yml."""
    match = re.search(r"intended\s+allowlist:\s*([^\n\"]+)", monitor_text, re.IGNORECASE)
    if match is None:
        return set()
    entries = set()
    for item in match.group(1).split(","):
        item = strip_host(item)
        if item:
            entries.add(item)
    return entries


def host_is_allowed(host, allowlist):
    """Return whether an exact or wildcard allowlist entry represents host."""
    if host in allowlist:
        return True
    for pattern in allowlist:
        if not pattern.startswith("*."):
            continue
        suffix = pattern[1:]
        apex = pattern[2:]
        if host != apex and host.endswith(suffix):
            return True
    return False


def public_endpoint_inventory(repo_root=REPO_ROOT):
    """Build the static public endpoint inventory from workflows and bootstrap.

    Besides literal URLs, the inventory records two public-file facts that do
    not spell out their endpoint as a URL: actions/github-script and gh api use
    the GitHub API, and an online pip download uses the public PyPI index and
    file host. Runtime marketplace/notification endpoints were already part of
    the documented design and remain covered by the notice preservation test.
    """
    hosts = set()
    workflow_dir = repo_root / ".github" / "workflows"
    for path in sorted(workflow_dir.glob("*.yml")) + sorted(workflow_dir.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        hosts.update(extract_url_hosts(text))
        if re.search(r"uses:\s*actions/github-script@", text):
            hosts.add("api.github.com")
        if re.search(r"\bgh\s+api\b", text):
            hosts.add("api.github.com")
        if re.search(r"python\s+-m\s+pip\s+download\b", text):
            hosts.update({"pypi.org", "files.pythonhosted.org"})

    script_text = (repo_root / ".github" / "scripts" / "prepare_git_crypt.sh").read_text(
        encoding="utf-8"
    )
    hosts.update(extract_url_hosts(script_text))
    hosts.update(extract_shell_fallback_hosts(script_text))
    return {host for host in hosts if host}


class EgressAllowlistInventoryTests(unittest.TestCase):
    def test_documented_allowlist_covers_public_endpoint_inventory(self):
        allowlist = extract_documented_allowlist(MONITOR_WORKFLOW.read_text(encoding="utf-8"))
        missing = {
            host
            for host in public_endpoint_inventory()
            if not host_is_allowed(host, allowlist)
        }
        self.assertEqual(set(), missing)

    def test_notice_remains_truthful_in_audit_mode(self):
        text = MONITOR_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("egress-policy: audit", text)
        self.assertIn("Block mode is a separate follow-up", text)
        self.assertIn("intended allowlist:", text)
        for host in ("csfloat.com", "discord.com"):
            self.assertIn(host, extract_documented_allowlist(text))

    def test_inventory_infers_api_and_pypi_endpoints_from_command_markers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            workflow_dir = root / ".github" / "workflows"
            script_dir = root / ".github" / "scripts"
            workflow_dir.mkdir(parents=True)
            script_dir.mkdir(parents=True)
            (workflow_dir / "synthetic.yml").write_text(
                'steps:\n'
                '  - uses: actions/github-script@0123456789abcdef\n'
                '  - run: created="$(gh api repos/example)"\n'
                '  - run: python -m pip download -r requirements.txt\n',
                encoding="utf-8",
            )
            (script_dir / "prepare_git_crypt.sh").write_text("", encoding="utf-8")
            self.assertEqual(
                {"api.github.com", "pypi.org", "files.pythonhosted.org"},
                public_endpoint_inventory(root),
            )

    def test_url_host_parser_normalizes_duplicates_case_and_trailing_punctuation(self):
        text = (
            'curl "https://API.GitHub.com/repos", https://api.github.com. '
            "http://mirrors.edge.kernel.org/ubuntu/; not-a-url://example.org"
        )
        self.assertEqual(
            {"api.github.com", "mirrors.edge.kernel.org"},
            extract_url_hosts(text),
        )

    def test_url_host_parser_handles_empty_unicode_and_missing_urls(self):
        self.assertEqual(set(), extract_url_hosts(""))
        self.assertEqual(set(), extract_url_hosts("no endpoints here"))
        self.assertEqual({"example.com"}, extract_url_hosts("https://example.com/é"))

    def test_shell_fallback_parser_ignores_comments_and_extracts_host_arguments(self):
        script = """
        # https://commented.example.net must not count
        for h in azure.archive.ubuntu.com archive.ubuntu.com; do pin_host "$h"; done
        curl --resolve dns.google:443:8.8.8.8 https://dns.google/resolve
        printf 'http://mirrors.edge.kernel.org/ubuntu/\\t'
        """
        self.assertEqual(
            {
                "azure.archive.ubuntu.com",
                "archive.ubuntu.com",
                "dns.google",
            },
            extract_shell_fallback_hosts(script),
        )

    def test_wildcards_match_subdomains_but_not_the_apex_or_unrelated_names(self):
        allowlist = {"*.githubusercontent.com", "github.com"}
        self.assertTrue(host_is_allowed("objects.githubusercontent.com", allowlist))
        self.assertFalse(host_is_allowed("githubusercontent.com", allowlist))
        self.assertFalse(host_is_allowed("notgithubusercontent.com", allowlist))
        self.assertTrue(host_is_allowed("github.com", allowlist))

    def test_allowlist_parser_handles_empty_missing_duplicate_and_spaced_entries(self):
        self.assertEqual(set(), extract_documented_allowlist(""))
        self.assertEqual(set(), extract_documented_allowlist("intended allowlist:"))
        self.assertEqual(
            {"github.com", "api.github.com"},
            extract_documented_allowlist(
                'intended allowlist: github.com, api.github.com, github.com"'
            ),
        )


if __name__ == "__main__":
    unittest.main()

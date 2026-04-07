#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "requests",
#     "pyyaml",
# ]
# ///
"""imgdl — Unified Image Downloader for Fedora, CentOS Stream, ELN, RHEL, etc."""

import argparse
import hashlib
import html.parser
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests
import yaml


# ---------------------------------------------------------------------------
# HTML directory listing parser
# ---------------------------------------------------------------------------
class DirListingParser(html.parser.HTMLParser):
    """Extract href links from an Apache/nginx directory listing page."""

    def __init__(self):
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for name, value in attrs:
                if name == "href" and value and not value.startswith("?"):
                    # Strip query strings and fragments
                    value = value.split("?")[0].split("#")[0]
                    # Skip parent directory links
                    if value in ("../", "/"):
                        continue
                    self.links.append(value)


# ---------------------------------------------------------------------------
# Profile loading
# ---------------------------------------------------------------------------
def find_profile_path(name: str) -> Path | None:
    """Search for {name}.yaml in standard locations."""
    search_dirs = [
        Path("./profiles"),
        Path.home() / ".config" / "imgdl" / "profiles",
        Path(__file__).resolve().parent / "profiles",
    ]
    for d in search_dirs:
        candidate = d / f"{name}.yaml"
        if candidate.is_file():
            return candidate
    return None


def list_profiles() -> list[str]:
    """Return sorted list of available profile names."""
    seen: set[str] = set()
    search_dirs = [
        Path("./profiles"),
        Path.home() / ".config" / "imgdl" / "profiles",
        Path(__file__).resolve().parent / "profiles",
    ]
    for d in search_dirs:
        if d.is_dir():
            for f in d.glob("*.yaml"):
                seen.add(f.stem)
    return sorted(seen)


def load_profile(name: str) -> dict:
    """Load and return a profile dict, or exit with error."""
    path = find_profile_path(name)
    if path is None:
        print(f"Error: profile '{name}' not found", file=sys.stderr)
        print(f"Available profiles: {', '.join(list_profiles())}", file=sys.stderr)
        sys.exit(1)
    with open(path) as f:
        return yaml.safe_load(f)


# ---------------------------------------------------------------------------
# Download directory resolution
# ---------------------------------------------------------------------------
def resolve_download_dir(user_dir: str | None) -> Path:
    """Determine download directory: user-specified > ~/Downloads/iso > ~/Downloads > cwd."""
    if user_dir:
        p = Path(user_dir).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        return p

    home = Path.home()
    iso_dir = home / "Downloads" / "iso"
    if iso_dir.is_dir():
        return iso_dir
    dl_dir = home / "Downloads"
    if dl_dir.is_dir():
        return dl_dir
    return Path(".")


# ---------------------------------------------------------------------------
# Edition resolution
# ---------------------------------------------------------------------------
def resolve_edition(profile: dict, user_input: str | None) -> tuple[str, dict]:
    """Match user input against edition names/aliases. Returns (edition_key, edition_config)."""
    editions = profile.get("editions", {})
    if not editions:
        print("Error: profile has no editions defined", file=sys.stderr)
        sys.exit(1)

    # Use default if no input
    if not user_input:
        default = profile.get("defaults", {}).get("edition")
        if default and default in editions:
            return default, editions[default]
        # Return first edition
        key = next(iter(editions))
        return key, editions[key]

    user_lower = user_input.lower()

    # Exact match
    if user_lower in editions:
        return user_lower, editions[user_lower]

    # Alias match
    for key, cfg in editions.items():
        aliases = cfg.get("aliases", [])
        if user_lower in [a.lower() for a in aliases]:
            return key, cfg

    print(f"Error: unknown edition '{user_input}'", file=sys.stderr)
    print(f"Available editions: {', '.join(editions.keys())}", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------
def list_http_directory(session: requests.Session, url: str, debug: bool = False) -> list[str]:
    """GET url, parse HTML links, return list of filenames."""
    if not url.endswith("/"):
        url += "/"
    if debug:
        print(f"  [debug] GET {url}", file=sys.stderr)
    try:
        resp = session.get(url, timeout=30)
        if debug:
            print(f"  [debug] HTTP {resp.status_code}", file=sys.stderr)
        if resp.status_code != 200:
            return []
    except requests.RequestException as e:
        if debug:
            print(f"  [debug] HTTP error: {e}", file=sys.stderr)
        return []

    parser = DirListingParser()
    parser.feed(resp.text)
    # Strip trailing slashes for directory entries
    return [link.rstrip("/") for link in parser.links]


def http_file_size(session: requests.Session, url: str, debug: bool = False) -> int | None:
    """Get file size via HEAD request. Returns None if unavailable."""
    try:
        resp = session.head(url, timeout=15, allow_redirects=True)
        if resp.status_code == 200:
            cl = resp.headers.get("Content-Length")
            if cl:
                return int(cl)
    except requests.RequestException:
        pass
    return None


# ---------------------------------------------------------------------------
# URL resolution
# ---------------------------------------------------------------------------
def match_version(rule_pattern: str, version: str) -> bool:
    """Check if a version matches a rule's match_version pattern."""
    if rule_pattern == "*":
        return True
    # Support comma-separated values
    for pat in rule_pattern.split(","):
        pat = pat.strip()
        if pat == version:
            return True
        # Simple glob: "9*" matches "9", "9.5", etc.
        if pat.endswith("*") and version.startswith(pat[:-1]):
            return True
    return False


def resolve_url(
    session: requests.Session,
    profile: dict,
    version: str,
    edition_key: str,
    edition_cfg: dict,
    arch: str,
    mirror_name: str | None,
    extra_vars: dict,
    debug: bool = False,
) -> tuple[str, str, str, list[str]]:
    """Resolve the download URL for the given parameters.

    Returns (directory_url, file_pattern, mirror_url, filenames).
    """
    mirrors = profile.get("mirrors", {})
    url_rules = profile.get("url_rules", [])

    # Determine mirror
    if mirror_name:
        if mirror_name not in mirrors:
            print(f"Error: unknown mirror '{mirror_name}'", file=sys.stderr)
            print(f"Available mirrors: {', '.join(mirrors.keys())}", file=sys.stderr)
            sys.exit(1)
        base_mirror = mirrors[mirror_name]["url"]
    else:
        default_mirror_name = profile.get("defaults", {}).get("mirror")
        if default_mirror_name and default_mirror_name in mirrors:
            base_mirror = mirrors[default_mirror_name]["url"]
        else:
            # Use first mirror
            base_mirror = next(iter(mirrors.values()))["url"]

    # Build variable substitution dict
    variables = {
        "version": version,
        "arch": arch,
        "edition_dir": edition_cfg.get("edition_dir", ""),
        "media": edition_cfg.get("media", "iso"),
        "media_type": edition_cfg.get("media_type", ""),
        "edition_name": edition_cfg.get("edition_name", edition_key.capitalize()),
        "edition_key": edition_key,
    }
    variables.update(extra_vars)

    # Find matching rule
    for rule in url_rules:
        rule_version_pattern = rule.get("match_version", "*")
        if not match_version(rule_version_pattern, version):
            continue

        # Check additional match conditions
        match_conditions = rule.get("match", {})
        skip = False
        for mkey, mval in match_conditions.items():
            actual = variables.get(mkey, "")
            if isinstance(mval, list):
                if actual not in mval:
                    skip = True
                    break
            elif actual != mval:
                skip = True
                break
        if skip:
            continue

        if debug:
            print(f"  [debug] Matched rule: {rule.get('name', '?')}", file=sys.stderr)

        # Rule can override mirror
        rule_mirror_name = rule.get("mirror")
        if rule_mirror_name and rule_mirror_name in mirrors:
            mirror_url = mirrors[rule_mirror_name]["url"]
        else:
            mirror_url = base_mirror

        # Rule can override variables
        rule_vars = rule.get("variables", {})
        variables.update(rule_vars)

        file_pattern = rule.get("file_pattern", "")
        file_pattern = file_pattern.format(**variables)

        # Try url_path (single) or url_paths (list)
        url_paths = rule.get("url_paths", [])
        if not url_paths:
            single = rule.get("url_path", "")
            if single:
                url_paths = [single]

        for url_path in url_paths:
            formatted_path = url_path.format(**variables)
            full_url = mirror_url.rstrip("/") + "/" + formatted_path.lstrip("/")
            if not full_url.endswith("/"):
                full_url += "/"

            if debug:
                print(f"  [debug] Trying: {full_url}", file=sys.stderr)

            # Check if directory exists (has content)
            files = list_http_directory(session, full_url, debug)
            if files:
                return full_url, file_pattern, mirror_url, files

        # If no url_paths worked but rule matched, report error
        print(f"Error: matched rule '{rule.get('name', '?')}' but no directory found", file=sys.stderr)
        if debug:
            for url_path in url_paths:
                formatted_path = url_path.format(**variables)
                full_url = mirror_url.rstrip("/") + "/" + formatted_path.lstrip("/")
                print(f"  Tried: {full_url}", file=sys.stderr)
        sys.exit(1)

    print(f"Error: no URL rule matched version '{version}'", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
# File matching
# ---------------------------------------------------------------------------
def match_files(filenames: list[str], pattern: str) -> str | None:
    """Filter filenames by regex pattern, return best match (longest name)."""
    regex = re.compile(pattern)
    matches = [f for f in filenames if regex.search(f)]
    if not matches:
        return None
    # Sort by length descending — longest name is typically the most specific/latest
    matches.sort(key=len, reverse=True)
    return matches[0]


# ---------------------------------------------------------------------------
# Download with resume
# ---------------------------------------------------------------------------
def format_size(nbytes: int) -> str:
    """Format byte count as human-readable string."""
    if nbytes >= 1_073_741_824:
        return f"{nbytes / 1_073_741_824:.1f} GB"
    if nbytes >= 1_048_576:
        return f"{nbytes / 1_048_576:.1f} MB"
    if nbytes >= 1024:
        return f"{nbytes / 1024:.1f} KB"
    return f"{nbytes} B"


def download_file(
    session: requests.Session,
    url: str,
    local_path: Path,
    dry_run: bool = False,
    debug: bool = False,
) -> bool:
    """Download file with resume support. Returns True if file is complete."""
    if dry_run:
        print(f"Would download: {url}")
        print(f"          to: {local_path}")
        return True

    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_size = local_path.stat().st_size if local_path.exists() else 0

    # Check remote size
    remote_size = http_file_size(session, url, debug)

    if remote_size and local_size == remote_size:
        print(f"Already downloaded: {local_path.name} ({format_size(remote_size)})")
        return True

    if local_size > 0 and remote_size and local_size > remote_size:
        print(f"Warning: local file is larger than remote ({format_size(local_size)} > {format_size(remote_size)})")
        print(f"Removing and re-downloading...")
        local_path.unlink()
        local_size = 0

    # Setup resume headers
    headers = {}
    if local_size > 0:
        headers["Range"] = f"bytes={local_size}-"
        print(f"Resuming download from {format_size(local_size)}...")

    if debug:
        print(f"  [debug] GET {url}", file=sys.stderr)
        if headers:
            print(f"  [debug] Headers: {headers}", file=sys.stderr)

    try:
        resp = session.get(url, headers=headers, stream=True, timeout=30)
    except requests.RequestException as e:
        print(f"Error: download failed: {e}", file=sys.stderr)
        return False

    if resp.status_code == 416:
        # Range not satisfiable — file may be complete
        print(f"Already downloaded: {local_path.name}")
        return True

    if resp.status_code not in (200, 206):
        print(f"Error: HTTP {resp.status_code} for {url}", file=sys.stderr)
        return False

    # Determine total size for progress
    content_length = resp.headers.get("Content-Length")
    if content_length:
        total_remaining = int(content_length)
    else:
        total_remaining = None

    total_size = (local_size + total_remaining) if total_remaining else remote_size

    mode = "ab" if resp.status_code == 206 else "wb"
    if resp.status_code == 200:
        local_size = 0  # Full download, reset counter

    downloaded = local_size
    chunk_size = 65536

    try:
        with open(local_path, mode) as f:
            for chunk in resp.iter_content(chunk_size=chunk_size):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size:
                        pct = downloaded * 100 / total_size
                        print(
                            f"\r  {format_size(downloaded)} / {format_size(total_size)}"
                            f"  ({pct:.1f}%)",
                            end="",
                            flush=True,
                        )
                    else:
                        print(f"\r  {format_size(downloaded)}", end="", flush=True)
    except KeyboardInterrupt:
        print(f"\nDownload interrupted. Resume by running the same command again.")
        sys.exit(130)

    print()  # newline after progress
    print(f"Downloaded: {local_path.name} ({format_size(downloaded)})")
    return True


# ---------------------------------------------------------------------------
# Checksum verification
# ---------------------------------------------------------------------------
def verify_checksum(
    session: requests.Session,
    dir_url: str,
    filenames: list[str],
    local_file: Path,
    checksum_config: dict,
    debug: bool = False,
) -> bool | None:
    """Verify checksum of local_file. Returns True/False/None (no checksum found)."""
    if not checksum_config:
        return None

    algorithm = checksum_config.get("algorithm", "sha256")
    cs_file_pattern = checksum_config.get("file_pattern", ".*CHECKSUM$")

    # Find checksum file in directory listing
    cs_regex = re.compile(cs_file_pattern)
    cs_files = [f for f in filenames if cs_regex.search(f)]

    if not cs_files:
        if debug:
            print(f"  [debug] No checksum file matching '{cs_file_pattern}' found", file=sys.stderr)
        return None

    # Prefer the most specific checksum file (longest name)
    cs_files.sort(key=len, reverse=True)
    cs_filename = cs_files[0]
    cs_url = dir_url.rstrip("/") + "/" + cs_filename

    if debug:
        print(f"  [debug] Checksum file: {cs_url}", file=sys.stderr)

    # Download checksum file
    try:
        resp = session.get(cs_url, timeout=30)
        if resp.status_code != 200:
            if debug:
                print(f"  [debug] Failed to download checksum file: HTTP {resp.status_code}", file=sys.stderr)
            return None
    except requests.RequestException as e:
        if debug:
            print(f"  [debug] Failed to download checksum file: {e}", file=sys.stderr)
        return None

    cs_content = resp.text
    target_name = local_file.name

    # Parse checksum file — support multiple formats:
    # Format 1: SHA256 (filename) = hexdigest
    # Format 2: hexdigest  filename
    # Format 3: hexdigest *filename
    expected_hash = None
    for line in cs_content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        # Format 1: "SHA256 (Fedora-KDE-Live-x86_64-43-1.6.iso) = abcdef..."
        m = re.match(r"(?:SHA\d+|MD5)\s+\((.+?)\)\s*=\s*([0-9a-fA-F]+)", line)
        if m:
            fname, digest = m.group(1), m.group(2)
            if fname == target_name:
                expected_hash = digest.lower()
                break
            continue

        # Format 2/3: "abcdef...  filename" or "abcdef... *filename"
        m = re.match(r"([0-9a-fA-F]+)\s+[*]?(.+)", line)
        if m:
            digest, fname = m.group(1), m.group(2).strip()
            if fname == target_name:
                expected_hash = digest.lower()
                break

    if expected_hash is None:
        if debug:
            print(f"  [debug] No checksum entry found for '{target_name}' in {cs_filename}", file=sys.stderr)
        return None

    # Compute local hash
    print(f"Verifying {algorithm} checksum...")
    h = hashlib.new(algorithm)
    with open(local_file, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    actual_hash = h.hexdigest().lower()

    if actual_hash == expected_hash:
        print(f"Checksum OK: {target_name}")
        return True
    else:
        print(f"CHECKSUM MISMATCH for {target_name}!", file=sys.stderr)
        print(f"  Expected: {expected_hash}", file=sys.stderr)
        print(f"  Actual:   {actual_hash}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser(profile: dict | None = None) -> argparse.ArgumentParser:
    """Build the argument parser, optionally with profile-specific extra args."""
    parser = argparse.ArgumentParser(
        prog="imgdl",
        description="Unified Image Downloader",
    )
    parser.add_argument("profile", nargs="?", metavar="PROFILE",
                        help="Profile name (fedora, centos-stream, eln, rhel, ...)")
    parser.add_argument("version", nargs="?", metavar="VERSION",
                        help="Release version (e.g., 43, rawhide, 10)")
    parser.add_argument("edition", nargs="?", metavar="EDITION",
                        help="Edition/variant (e.g., workstation, kde, server)")

    parser.add_argument("-m", "--mirror", metavar="NAME",
                        help="Use named mirror from profile")
    parser.add_argument("-a", "--arch", metavar="ARCH",
                        help="Architecture (default: from profile or x86_64)")
    parser.add_argument("-d", "--dir", metavar="DIR",
                        help="Download directory")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="Show what would be downloaded without downloading")
    parser.add_argument("--checksum", action="store_true", default=None,
                        help="Always verify checksum")
    parser.add_argument("--no-checksum", action="store_true",
                        help="Skip checksum verification")
    parser.add_argument("--debug", action="store_true",
                        help="Show debug output")
    parser.add_argument("--list-editions", action="store_true",
                        help="List available editions for the profile")
    parser.add_argument("--list-profiles", action="store_true",
                        help="List available profiles")

    # Add profile-specific extra args
    if profile:
        for extra in profile.get("extra_args", []):
            kwargs: dict = {}
            if extra.get("action"):
                kwargs["action"] = extra["action"]
            if extra.get("help"):
                kwargs["help"] = extra["help"]
            if extra.get("choices"):
                kwargs["choices"] = extra["choices"]
            if extra.get("default") is not None:
                kwargs["default"] = extra["default"]
            if extra.get("metavar"):
                kwargs["metavar"] = extra["metavar"]
            parser.add_argument(extra["name"], **kwargs)

    return parser


def collect_extra_vars(args: argparse.Namespace, profile: dict) -> dict:
    """Collect variables set by profile-specific extra_args."""
    extra_vars: dict = {}
    for extra in profile.get("extra_args", []):
        arg_name = extra["name"].lstrip("-").replace("-", "_")
        value = getattr(args, arg_name, None)
        if value is not None:
            # value_map: map each choice value to a dict of variables
            value_map = extra.get("value_map", {})
            if value_map and not isinstance(value, bool) and str(value) in value_map:
                extra_vars.update(value_map[str(value)])
            # sets: simple key-value pairs
            sets = extra.get("sets", {})
            if sets:
                if isinstance(value, bool) and value:
                    extra_vars.update(sets)
                elif not isinstance(value, bool):
                    for skey, sval in sets.items():
                        extra_vars[skey] = sval.format(value=value) if isinstance(sval, str) and "{value}" in sval else sval
            # Also store the raw value
            extra_vars[arg_name] = value
    return extra_vars


def display_path(p: Path) -> str:
    """Display path with ~ for home directory."""
    try:
        return str(Path("~") / p.relative_to(Path.home()))
    except ValueError:
        return str(p)


def main():
    # First pass: get profile name (before profile-specific args)
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument("profile", nargs="?")
    pre_parser.add_argument("--list-profiles", action="store_true")
    pre_args, _ = pre_parser.parse_known_args()

    if pre_args.list_profiles:
        profiles = list_profiles()
        if profiles:
            print("Available profiles:")
            for p in profiles:
                prof = load_profile(p)
                desc = prof.get("description", "")
                print(f"  {p:20s} {desc}")
        else:
            print("No profiles found.")
        sys.exit(0)

    if not pre_args.profile:
        build_parser().print_help()
        sys.exit(1)

    # Load profile and rebuild parser with extra args
    profile = load_profile(pre_args.profile)
    parser = build_parser(profile)
    args = parser.parse_args()

    # --list-editions
    if args.list_editions:
        editions = profile.get("editions", {})
        print(f"Available editions for {profile.get('name', args.profile)}:")
        for key, cfg in editions.items():
            aliases = cfg.get("aliases", [])
            alias_str = f" (aliases: {', '.join(aliases)})" if aliases else ""
            print(f"  {key:20s}{alias_str}")
        sys.exit(0)

    # Require version (unless profile has a default)
    version = args.version
    if not version:
        default_version = profile.get("defaults", {}).get("version")
        if default_version:
            version = str(default_version)
        else:
            print("Error: VERSION is required", file=sys.stderr)
            parser.print_usage(sys.stderr)
            sys.exit(1)

    # Resolve edition
    edition_key, edition_cfg = resolve_edition(profile, args.edition)

    # Resolve arch
    arch = args.arch or profile.get("defaults", {}).get("arch", "x86_64")

    # Collect extra variables from profile-specific args
    extra_vars = collect_extra_vars(args, profile)

    # Resolve download directory
    dl_dir = resolve_download_dir(args.dir)

    # Print summary
    print(f"Profile: {profile.get('name', args.profile)}")
    print(f"Version: {version}")
    print(f"Edition: {edition_key}")
    print(f"Arch:    {arch}")
    print(f"Dir:     {display_path(dl_dir)}")
    print()

    # Create session
    session = requests.Session()
    session.headers["User-Agent"] = "imgdl/1.0"

    # Resolve URL
    dir_url, file_pattern, mirror_url, filenames = resolve_url(
        session, profile, version, edition_key, edition_cfg, arch,
        args.mirror, extra_vars, args.debug,
    )

    if args.debug:
        print(f"  [debug] Directory URL: {dir_url}", file=sys.stderr)
        print(f"  [debug] File pattern: {file_pattern}", file=sys.stderr)

    matched = match_files(filenames, file_pattern)
    if not matched:
        print(f"Error: no file matching pattern '{file_pattern}' in:", file=sys.stderr)
        print(f"  {dir_url}", file=sys.stderr)
        if args.debug:
            print(f"  [debug] Available files:", file=sys.stderr)
            for f in sorted(filenames):
                print(f"    {f}", file=sys.stderr)
        sys.exit(1)

    file_url = dir_url.rstrip("/") + "/" + matched
    local_path = dl_dir / matched

    print(f"File:    {matched}")
    print(f"URL:     {file_url}")
    print()

    if args.dry_run:
        print(f"Dry run — would download to: {display_path(local_path)}")
        sys.exit(0)

    # Download
    ok = download_file(session, file_url, local_path, debug=args.debug)
    if not ok:
        sys.exit(1)

    # Checksum verification
    do_checksum = True
    if args.no_checksum:
        do_checksum = False
    elif args.checksum:
        do_checksum = True

    checksum_config = profile.get("checksum")
    if do_checksum and checksum_config:
        result = verify_checksum(
            session, dir_url, filenames, local_path, checksum_config, args.debug,
        )
        if result is False:
            sys.exit(1)
        elif result is None:
            if args.debug:
                print("  [debug] No checksum file found, skipping verification", file=sys.stderr)
    elif do_checksum and not checksum_config:
        if args.debug:
            print("  [debug] No checksum config in profile, skipping", file=sys.stderr)

    print()
    print(f"Done: {display_path(local_path)}")


if __name__ == "__main__":
    main()

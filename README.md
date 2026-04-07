# imgdl

A unified command-line tool for downloading Linux distribution images (ISOs, qcow2, etc.) from official mirrors. Supports Fedora, CentOS Stream, ELN, AlmaLinux, and others with resume support and checksum verification.

## Requirements

- Python 3.11+
- [uv](https://github.com/astral-sh/uv) (for automatic dependency management)

## Usage

```
imgdl.py PROFILE VERSION [EDITION] [options]
```

Run directly -- `uv` handles the rest:

```sh
./imgdl.py fedora 43 workstation
```

### Listing available profiles

```sh
./imgdl.py --list-profiles
```

### Listing editions for a profile

```sh
./imgdl.py fedora --list-editions
```

## Examples

### Fedora

```sh
# Download Fedora 43 Workstation Live ISO
./imgdl.py fedora 43 workstation

# Fedora 43 KDE spin
./imgdl.py fedora 43 kde

# Fedora 43 Server (netinst by default, use --dvd for full DVD)
./imgdl.py fedora 43 server
./imgdl.py fedora 43 server --dvd

# Fedora 43 Cloud qcow2 image
./imgdl.py fedora 43 cloud

# Fedora Rawhide Workstation
./imgdl.py fedora rawhide workstation

# Fedora Silverblue (immutable desktop)
./imgdl.py fedora 43 silverblue

# Fedora for aarch64
./imgdl.py fedora 43 server -a aarch64
```

### CentOS Stream

```sh
# CentOS Stream 10 boot ISO
./imgdl.py centos-stream 10

# CentOS Stream 10 DVD ISO
./imgdl.py centos-stream 10 --dvd

# CentOS Stream 10 GNOME Live
./imgdl.py centos-stream 10 gnome

# CentOS Stream 9 cloud image
./imgdl.py centos-stream 9 cloud
```

### AlmaLinux

```sh
# AlmaLinux 9 boot ISO
./imgdl.py almalinux 9

# AlmaLinux 9 GNOME Live
./imgdl.py almalinux 9 gnome

# AlmaLinux 9 cloud image
./imgdl.py almalinux 9 cloud
```

### Fedora ELN

```sh
# Latest ELN boot ISO
./imgdl.py eln latest

# ELN DVD
./imgdl.py eln latest --dvd
```

## Options

| Option | Description |
|---|---|
| `-m, --mirror NAME` | Use a specific named mirror from the profile |
| `-a, --arch ARCH` | Target architecture (default: x86_64) |
| `-d, --dir DIR` | Download directory (default: `~/Downloads/iso`, `~/Downloads`, or `.`) |
| `-n, --dry-run` | Show what would be downloaded without downloading |
| `--checksum` | Always verify checksum after download |
| `--no-checksum` | Skip checksum verification |
| `--debug` | Show debug output (HTTP requests, matched rules, etc.) |

Some profiles add extra options (e.g. `--dvd`, `--content`, `--updates`). Use `--help` with a profile to see all options:

```sh
./imgdl.py fedora --help
```

## Custom profiles

Profiles are searched in the following locations (first match wins):

1. `./profiles/`
2. `~/.config/imgdl/profiles/`
3. The `profiles/` directory next to `imgdl.py`

Create a YAML file in any of these directories to add your own profile. See the existing profiles in `profiles/` for the format.

## License

MIT

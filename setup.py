#!/usr/bin/env python3
"""Interactive TweetMapper installation. Python 3.9+, standard library only."""
from __future__ import annotations

import argparse
import copy
from contextlib import contextmanager
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent
COMPOSE_VERSION = "v5.6.0"
BUILDX_VERSION = "v0.38.1"
SECRET_KEYS = {"TWITTERAPIIO_KEY", "FLASK_SECRET_KEY", "FLASK_SECRET_KEY_FALLBACKS",
               "GEOSERVER_USER", "GEOSERVER_PASSWORD"}
MODES = ("local", "aws-new", "aws-existing", "aws-host")
SETTINGS_KEYS = {"mode", "project_name", "volume_name", "bind_data_dir", "require_data_mount", "port",
    "access", "domain", "base_path", "identity_mode", "identity_header", "admin_actors", "secrets_provider",
    "secrets", "secret_arn", "region", "install_docker", "output_dir", "env_file", "compose_file",
    "source_env_file", "stack_name", "kms_key_arn", "instance_id", "instance_type", "data_volume_size",
    "key_name", "ssh_host", "ssh_user", "ssh_key", "ssh_cidr", "geoserver_url", "app_dir", "traefik_network", "entrypoint",
    "certresolver", "gateway_middlewares", "trusted_proxy_count", "change_access", "change_identity"}
SOURCE_DIRS = {"backend_api", "backend_services", "frontend_ui", "docker", "scripts", "deploy", "docs", "tests"}
SOURCE_FILES = {"setup.py", "Makefile", "README.md", "AGENTS.md", "CLAUDE.md", ".env.example", ".python-version", ".dockerignore", ".gitignore"}
EXCLUDED = {".git", ".aws", ".ssh", ".tweetmapper", "node_modules", "__pycache__", ".venv",
            "venv", "data", "backups", "build", "coverage", ".pytest_cache", ".cache", "logs", "uploads",
            "secrets", "keys", ".docker", ".npmrc", ".pypirc", ".netrc"}
PRIVATE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db", ".log",
                    ".jsonl", ".bak", ".backup"}
REDACTIONS: list[str] = []
CREDENTIAL_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key",
    "x-forwarded-authorization", "x-forwarded-access-token", "x-auth-request-access-token",
    "x-amzn-oidc-data", "x-amzn-oidc-accesstoken"}
STATIC_AWS_KEYS = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                   "AWS_PROFILE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE",
                   "AWS_ROLE_ARN", "AWS_ROLE_SESSION_NAME", "AWS_WEB_IDENTITY_TOKEN_FILE",
                   "AWS_CONTAINER_CREDENTIALS_FULL_URI", "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
                   "AWS_CONTAINER_AUTHORIZATION_TOKEN", "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
                   "AWS_EC2_METADATA_DISABLED"}


class SetupError(Exception):
    pass


_BANNER_CELLS = ('000000000ac000cfdcc0', '00000cccceffffffff70', '8c33333000bffffff700', '2dc400000ccefffff400', '00cb333333333bf10000', '003fccccccccce710000', '00087333333b40000000', '0000bffff73300000000', '00002bcfe30000000000', '00000a10000000000000')
_BANNER_BIRD = (509440, 523776, 261120, 130560, 0, 0, 0, 0, 0, 0)
_BANNER_TITLE_CELLS = ('affffc000000000000000e88f54efc000000000000000000000000', '02f5fc48c0c0cec00cd48fdaffffffced48ccc08ccc08cd40cc400', '00f5fa5efff8fce5edcfdf1afbe5ff3ce5a7fa5a7fb5fdcfdfffd4', '00f5f5ffaf52f294b53cff4afaf1fff1adaffe5adfe5b71cffff00', '003ff521f3ff233fd333f2313f3f3f3333a733fa733f2331f3ff00', '000230003123003330233303333232323325f73a5f733033312300', '000000000000000000000000000000000000b5002f500000000000')
_BANNER_TITLE_TONES = ('322221000000000000000313321321000000000000000000000000', '013213333030333003333323221321333333330333303333033300', '003213232133333233331323223331333232132321223233131111', '003211333333222332231323232231333232132321323223131100', '003111221211233112331223212131333232331323313233131100', '000110001111001110111101111111111132111321111011111100', '000000000000000000000000000000000000110011100000000000')
_BANNER_WORDMARK = ('     ______                           __', '    /\\__  _\\                         /\\ \\__', '    \\/_/\\ \\/ __  __  __     __     __\\ \\ ,_\\', "       \\ \\ \\/\\ \\/\\ \\/\\ \\  /'__`\\ /'__`\\ \\ \\/", '        \\ \\ \\ \\ \\_/ \\_/ \\/\\  __//\\  __/\\ \\ \\_', "         \\ \\_\\ \\___x___/'\\ \\____\\ \\____\\\\ \\__\\", '          \\/_/\\/__//__/   \\/____/\\/____/ \\/__/', '', " /'\\_/`\\", '/\\      \\     __     _____   _____      __   _ __', "\\ \\ \\__\\ \\  /'__`\\  /\\ '__`\\/\\ '__`\\  /'__`\\/\\`'__\\", ' \\ \\ \\_/\\ \\/\\ \\L\\.\\_\\ \\ \\L\\ \\ \\ \\L\\ \\/\\  __/\\ \\ \\/', '  \\ \\_\\\\ \\_\\ \\__/.\\_\\\\ \\ ,__/\\ \\ ,__/\\ \\____\\\\ \\_\\', '   \\/_/ \\/_/\\/__/\\/_/ \\ \\ \\/  \\ \\ \\/  \\/____/ \\/_/', '                       \\ \\_\\   \\ \\_\\', '                        \\/_/    \\/_/')


def banner():
    """Render rounded lettering with a beveled face and offset extrusion."""
    columns = shutil.get_terminal_size(fallback=(80, 24)).columns
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb"
    glyphs = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"
    try:
        (glyphs + "░").encode(getattr(sys.stdout, "encoding", None) or "utf-8")
        unicode_ok = os.getenv("TERM") != "dumb"
    except (UnicodeError, LookupError):
        unicode_ok = False
    ascii_glyphs = tuple(" .:+#"[bin(value).count("1")] for value in range(16))
    def paint(cells, tones, palette, shadow=False):
        output = []
        for row, encoded in enumerate(cells):
            line = ""
            current = None
            for column, value in enumerate(encoded):
                bits = int(value, 16)
                tone = tones(row, column)
                shade = palette[tone]
                if color and bits and shade != current:
                    line += "\033[38;5;" + str(shade) + "m"
                    current = shade
                char = glyphs[bits] if unicode_ok else ascii_glyphs[bits]
                if shadow and tone == 1 and bits and not color:
                    char = "░"
                line += char
            output.append(line + ("\033[0m" if color else ""))
        return output
    def label(text, muted=False):
        if not color:
            return text
        return ("\033[38;5;245m" if muted else "\033[1;97m") + text + "\033[0m"
    shades = (51, 51, 45, 45, 39, 39, 38, 32, 31, 30)
    emblem = paint(_BANNER_CELLS,
        lambda row, column: 10 if _BANNER_BIRD[row] & (1 << column) else row,
        shades + (255,))
    if unicode_ok and color:
        title = paint(_BANNER_TITLE_CELLS,
            lambda row, column: int(_BANNER_TITLE_TONES[row][column]),
            (0, 24, 153, 231), shadow=True)
        width = len(_BANNER_TITLE_CELLS[0])
    else:
        title = [label(line) for line in _BANNER_WORDMARK]
        width = max(map(len, _BANNER_WORDMARK))
    print()
    if columns >= 20 + 3 + width:
        height = max(len(emblem), len(title) + 2)
        top = max(0, (height - len(title) - 2 + 1) // 2)
        right = [""] * top + title + [
            label("WEATHER EVIDENCE. MAPPED.".center(width), True),
            label("LOCAL + AWS / SETUP".center(width), True)]
        right += [""] * (height - len(right))
        left = [" " * 20] * ((height - len(emblem)) // 2) + emblem
        left += [" " * 20] * (height - len(left))
        indent = " " * max(0, (columns - (20 + 3 + width)) // 2)
        for mark, text in zip(left, right):
            print(indent + mark + "   " + text)
    elif columns >= 28:
        for line in emblem:
            print(" " * max(0, (columns - 20) // 2) + line)
        print()
        if columns >= width:
            for line in title:
                print(" " * ((columns - width) // 2) + line)
        else:
            print(label("TweetMapper".center(columns)))
        print(label("WEATHER EVIDENCE. MAPPED.".center(columns), True))
    else:
        print(label("TweetMapper"))
        print(label("Weather evidence", True))
    print()


def redact(value):
    text = str(value)
    for item in REDACTIONS:
        if item:
            text = text.replace(item, "[redacted]")
    return text


class Runner:
    def run(self, argv, *, capture=False, check=True, input_data=None, env=None):
        argv = [str(arg) for arg in argv]
        try:
            result = subprocess.run(argv, input=input_data, text=True,
                                    stdout=subprocess.PIPE if capture else None,
                                    stderr=subprocess.PIPE if capture else None, env=env)
        except FileNotFoundError:
            raise SetupError("Required command is missing: " + argv[0]) from None
        if check and result.returncode:
            raise SetupError(redact(f"{argv[0]} failed: {(result.stderr or 'see command output above').strip()}")) from None
        return result


def private_dir(path):
    path = Path(path)
    if path.is_symlink():
        raise SetupError("A setup directory must not be a symbolic link: " + str(path))
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def write_private(path, text):
    path = Path(path)
    if path.is_symlink():
        raise SetupError("Refusing to replace a symbolic-link configuration file")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def parse_env(text):
    """Read dotenv data without shell evaluation or variable interpolation."""
    result = {}
    for line in text.splitlines():
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
        if not match:
            continue
        key, raw = match.groups()
        if raw[:1] in ("'", '"'):
            quote = raw[0]
            if quote == '"':
                try:
                    # Generated double-quoted values use JSON escapes plus
                    # Compose's escaped-dollar syntax, never interpolation.
                    decoded, _ = json.JSONDecoder().raw_decode(raw.replace("\\$", "$"))
                    result[key] = decoded
                    continue
                except ValueError:
                    pass  # Also accept older dotenv files with literal escapes.
            chars = []
            pos = 1
            while pos < len(raw):
                char = raw[pos]
                if char == quote:
                    break
                if quote == "'" and char == "\\":
                    end = pos
                    while end < len(raw) and raw[end] == "\\":
                        end += 1
                    count = end - pos
                    if end < len(raw) and raw[end] == quote and count % 2:
                        chars.append("\\" * (count - 1) + quote)
                        pos = end + 1
                    else:
                        chars.append("\\" * count)
                        pos = end
                    continue
                if char == "\\" and pos + 1 < len(raw):
                    following = raw[pos + 1]
                    if following == quote or (quote == '"' and following == "\\"):
                        chars.append(following)
                        pos += 2
                        continue
                    if quote == '"' and following in "nrt":
                        chars.append({"n": "\n", "r": "\r", "t": "\t"}[following])
                        pos += 2
                        continue
                chars.append(char)
                pos += 1
            else:
                raise SetupError("Unterminated dotenv value for " + key)
            result[key] = "".join(chars)
        else:
            result[key] = re.split(r"\s+#", raw, maxsplit=1)[0].rstrip()
    return result


def env_literal(value):
    value = str(value)
    if any(char in value for char in ("\x00", "\r", "\n")):
        raise SetupError("Environment values must be single-line text")
    return json.dumps(value, ensure_ascii=False).replace("$", "\\$")


def render_env(original, updates, remove=()):
    remove = set(remove)
    keys = set(updates) | remove
    lines = []
    for line in original.splitlines():
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if not match or match.group(1) not in keys:
            lines.append(line)
    for key, value in updates.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise SetupError("Invalid environment variable name")
        lines.append(f"{key}={env_literal(value)}")
    return "\n".join(lines).rstrip() + "\n"


def valid_secret(value):
    return bool(value) and not str(value).lower().startswith(
        ("replace-with-", "your_", "generate_", "dev-secret-key-change"))


def validate_settings(settings):
    s = copy.deepcopy(settings)
    for key in ("mode", "project_name", "volume_name", "access", "domain", "base_path", "identity_mode",
                "identity_header", "admin_actors", "secrets_provider", "secret_arn", "region",
                "app_dir", "ssh_host", "ssh_user", "ssh_key", "stack_name", "instance_id", "ssh_cidr"):
        if key in s and not isinstance(s[key], str):
            raise SetupError("Expected text for " + key)
    s.setdefault("mode", "local")
    s.setdefault("project_name", "tweetmapper")
    s.setdefault("volume_name", s["project_name"] + "_tweetmapper-data")
    s.setdefault("port", 9000)
    s.setdefault("access", "tunnel")
    s.setdefault("base_path", "")
    s.setdefault("identity_mode", "browser")
    s.setdefault("identity_header", "")
    s.setdefault("admin_actors", "")
    s.setdefault("secrets_provider", "environment" if s["mode"] == "local" else "aws_secrets_manager")
    s.setdefault("secrets", {})
    s.setdefault("region", "")
    s.setdefault("secret_arn", "")
    s.setdefault("install_docker", False)
    if s["mode"] not in MODES:
        raise SetupError("Choose local, aws-new, aws-existing or aws-host")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", s["project_name"]):
        raise SetupError("Project name must use lowercase letters, numbers, hyphens or underscores")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", s["volume_name"]):
        raise SetupError("Invalid Docker volume name")
    if isinstance(s["port"], bool) or not str(s["port"]).isdigit() or not 1024 <= int(s["port"]) <= 65535:
        raise SetupError("Choose a port between 1024 and 65535")
    s["port"] = int(s["port"])
    if s["access"] not in ("tunnel", "traefik"):
        raise SetupError("Access must be tunnel or traefik")
    s["base_path"] = s["base_path"].rstrip("/")
    if s["base_path"] and (not re.fullmatch(r"/[A-Za-z0-9_./~-]+", s["base_path"])
                           or ".." in s["base_path"] or "//" in s["base_path"]):
        raise SetupError("Base path must be an absolute URL path without traversal")
    if s["access"] == "traefik":
        domain = s.get("domain", "")
        if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", domain):
            raise SetupError("A DNS hostname without scheme, port or path is required")
        for key, default in (("traefik_network", "traefik"), ("entrypoint", "websecure"),
                             ("certresolver", "myresolver")):
            s.setdefault(key, default)
            if not (key == "certresolver" and s[key] == "") and not re.fullmatch(r"[A-Za-z0-9_.-]+", s[key]):
                raise SetupError("Invalid gateway setting: " + key)
        s.setdefault("gateway_middlewares", "")
        if s["gateway_middlewares"] and not re.fullmatch(r"[A-Za-z0-9_.@-]+(?:,[A-Za-z0-9_.@-]+)*", s["gateway_middlewares"]):
            raise SetupError("Gateway middleware names must be a comma-separated Traefik middleware list")
    elif s["base_path"]:
        raise SetupError("The loopback/tunnel profile uses the root URL; choose Traefik for a base path")
    if s["identity_mode"] not in ("browser", "gateway", "auto"):
        raise SetupError("Identity mode must be browser, gateway or auto")
    if s["identity_mode"] == "gateway":
        if s["access"] != "traefik" or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,127}", s["identity_header"]):
            raise SetupError("Gateway identity requires Traefik and a trusted principal header")
    if s["identity_header"].lower() in CREDENTIAL_HEADERS:
        raise SetupError("Identity headers must contain a stable principal, not credentials")
    elif s["identity_mode"] == "browser" and s["identity_header"]:
        raise SetupError("Browser identity must not configure a gateway header")
    if s["secrets_provider"] not in ("environment", "aws_secrets_manager"):
        raise SetupError("Unknown secret source")
    if s["mode"] in ("aws-new", "aws-existing"):
        if not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-\d", s["region"]):
            raise SetupError("An AWS region is required")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,99}", s.get("stack_name", "")):
            raise SetupError("Choose an AWS stack name using letters, numbers and hyphens")
        if s["secrets_provider"] != "aws_secrets_manager":
            raise SetupError("AWS provisioning uses Secrets Manager with an EC2 instance role")
        remote = s.setdefault("app_dir", "/opt/tweetmapper")
        if not re.fullmatch(r"/[A-Za-z0-9_./-]+", remote) or ".." in remote:
            raise SetupError("Remote installation directory must be a simple absolute path")
        for key in ("ssh_host", "ssh_user"):
            value = s.get(key, "")
            if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value):
                raise SetupError("Invalid SSH " + key)
    if s["mode"] == "aws-existing" and not re.fullmatch(r"i-[a-f0-9]{8,17}", s.get("instance_id", "")):
        raise SetupError("An existing EC2 instance ID is required")
    if s["mode"] == "aws-new":
        try:
            network = ipaddress.ip_network(s.get("ssh_cidr", ""), strict=False)
            if network.version != 4 or network.prefixlen < 8:
                raise ValueError()
        except ValueError:
            raise SetupError("Provide a restricted IPv4 SSH CIDR, usually your public IP followed by /32") from None
        s["ssh_cidr"] = str(network)
        s.setdefault("instance_type", "t3.large")
        if s["instance_type"] not in {"t3.large", "t3.xlarge", "t3.2xlarge", "m6i.large", "m6i.xlarge", "m6i.2xlarge"}:
            raise SetupError("Choose a supported x86 Nitro instance: t3 or m6i large, xlarge or 2xlarge")
        s.setdefault("data_volume_size", 60)
        if isinstance(s["data_volume_size"], bool) or not 32 <= int(s["data_volume_size"]) <= 16384:
            raise SetupError("Data volume size must be between 32 and 16384 GiB")
    for key in ("secret_arn", "kms_key_arn"):
        if s.get(key) and not re.fullmatch(r"arn:(aws|aws-us-gov|aws-cn):[A-Za-z0-9:/_.+=,@-]+", s[key]):
            raise SetupError("Invalid ARN for " + key)
    if s.get("secret_arn") and not re.fullmatch(r"arn:(aws|aws-us-gov|aws-cn):secretsmanager:[a-z0-9-]+:\d{12}:secret:[A-Za-z0-9/_+=.@-]+", s["secret_arn"]):
        raise SetupError("Use the complete Secrets Manager secret ARN")
    if s.get("secret_arn") and s.get("region") and s["secret_arn"].split(":")[3] != s["region"]:
        raise SetupError("The secret ARN must belong to the configured AWS region")
    if s.get("kms_key_arn") and not re.fullmatch(r"arn:(aws|aws-us-gov|aws-cn):kms:[a-z0-9-]+:\d{12}:key/[A-Za-z0-9-]+", s["kms_key_arn"]):
        raise SetupError("Use the KMS key ARN, not an alias")
    if s["mode"] == "aws-host" and s["secrets_provider"] == "aws_secrets_manager":
        if not s["secret_arn"] or not s["region"]:
            raise SetupError("AWS host setup requires the runtime secret ARN and region")
    if s.get("bind_data_dir"):
        remote_path = s["mode"] in ("aws-new", "aws-existing")
        if remote_path:
            raw = PurePosixPath(s["bind_data_dir"])
            if not raw.is_absolute() or ".." in raw.parts:
                raise SetupError("Remote data directories must be absolute Linux paths")
            path = Path(str(raw))
        else:
            path = Path(s["bind_data_dir"]).expanduser().resolve()
        normalize = (lambda value: Path(value)) if remote_path else (lambda value: Path(value).resolve())
        roots = {normalize(value) for value in ("/", "/etc", "/usr", "/var", "/home", "/root", "/opt", "/srv", "/tmp")}
        protected = [normalize(value) for value in ("/etc", "/usr", "/bin", "/sbin", "/lib", "/dev", "/proc", "/sys", "/boot", "/var/lib/docker", "/var/lib/containerd", "/var/run", "/var/log")]
        local_parent = not remote_path and (path == Path.home().resolve() or path == ROOT or path in ROOT.parents)
        if path in roots or local_parent or len(path.parts) < 3 or any(path.is_relative_to(item) for item in protected) or (path.parts[1] in ("home", "Users") and len(path.parts) <= 3):
            raise SetupError("Choose a dedicated data directory, never a system directory")
        s["bind_data_dir"] = str(path)
    for key in ("env_file", "source_env_file"):
        if s.get(key):
            path = Path(s[key]).expanduser().absolute()
            if path.is_relative_to(ROOT):
                rel = path.relative_to(ROOT)
                if not (any(part in (".tweetmapper", "secrets") for part in rel.parts)
                        or path.name.startswith(".env") or path.suffix == ".env"):
                    raise SetupError("Private environment files inside the checkout must use .env or a secrets/.tweetmapper directory")
    return s


def compose_document(settings, repo_root, env_file):
    s = validate_settings(settings)
    base = s["base_path"]
    origin = "https://" + s["domain"] if s["access"] == "traefik" else f"http://localhost:{s['port']}"
    common = {"restart": "unless-stopped", "pids_limit": 512}
    backend = {**common, "image": s["project_name"] + "-tweetmapper-backend:setup",
               "build": {"context": str(Path(repo_root).resolve()),
                                 "dockerfile": "docker/Dockerfile.backend"},
               "stop_grace_period": "45s", "mem_limit": "3g", "cpus": 2,
               "env_file": [str(Path(env_file).resolve())],
               "environment": {"FLASK_DEBUG": "false", "CORS_ORIGINS": origin,
                   "TWEETMAPPER_PROJECTS_DIR": "/data/projects", "TWEETMAPPER_ARCHIVE_DIR": "/data/archive",
                   "UPLOAD_FOLDER": "/data/uploads"},
               "volumes": ["tweetmapper-data:/data"],
               "extra_hosts": ["host.docker.internal:host-gateway"],
               "healthcheck": {"test": ["CMD", "python", "-c",
                   "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health',timeout=5)"],
                   "interval": "15s", "timeout": "10s", "retries": 6, "start_period": "30s"}}
    frontend = {**common, "image": s["project_name"] + "-tweetmapper-frontend:setup",
                "build": {"context": str(Path(repo_root).resolve()),
                  "dockerfile": "docker/Dockerfile.frontend", "args": {
                    "REACT_APP_API_URL": base + "/api", "REACT_APP_BASE_PATH": base or "/",
                    "PUBLIC_URL": base}}, "mem_limit": "256m", "cpus": 0.5,
                "pids_limit": 256, "depends_on": {"tweetmapper-backend": {"condition": "service_healthy"}},
                "healthcheck": {"test": ["CMD", "wget", "-q", "--spider", "http://127.0.0.1/"],
                                "interval": "15s", "timeout": "10s", "retries": 6}}
    document = {"name": s["project_name"], "services": {
        "tweetmapper-backend": backend, "tweetmapper-frontend": frontend},
        "volumes": {"tweetmapper-data": {"name": s["volume_name"]}}}
    if s.get("bind_data_dir"):
        document["volumes"]["tweetmapper-data"]["driver_opts"] = {
            "type": "none", "o": "bind", "device": s["bind_data_dir"]}
    if s["access"] == "traefik":
        tick = chr(96)
        rule = "Host(" + tick + s["domain"] + tick + ")"
        if base:
            rule += " && (Path(" + tick + base + tick + ") || PathPrefix(" + tick + base + "/" + tick + "))"
        router = s["project_name"]
        labels = {"traefik.enable": "true", "traefik.docker.network": s["traefik_network"],
                  f"traefik.http.routers.{router}.rule": rule,
                  f"traefik.http.routers.{router}.entrypoints": s["entrypoint"],
                  f"traefik.http.routers.{router}.tls": "true",
                  f"traefik.http.routers.{router}.priority": "300",
                  f"traefik.http.services.{router}.loadbalancer.server.port": "80"}
        if s["certresolver"]:
            labels[f"traefik.http.routers.{router}.tls.certresolver"] = s["certresolver"]
        middleware = [item for item in s.get("gateway_middlewares", "").split(",") if item]
        if base:
            middleware.append(router + "-strip")
            labels[f"traefik.http.middlewares.{router}-strip.stripprefix.prefixes"] = base
        if middleware:
            labels[f"traefik.http.routers.{router}.middlewares"] = ",".join(middleware)
        frontend.update(labels=labels, networks=["default", "gateway"])
        document["networks"] = {"default": {}, "gateway": {
            "external": True, "name": s["traefik_network"]}}
    else:
        frontend["ports"] = [f"127.0.0.1:{s['port']}:80"]
    # Compose interpolation also applies to JSON. All values here are literal.
    def literal(value):
        if isinstance(value, str):
            return value.replace("$", "$$")
        if isinstance(value, list):
            return [literal(item) for item in value]
        if isinstance(value, dict):
            return {key: literal(item) for key, item in value.items()}
        return value
    return literal(document)


def secret_payload(settings, existing_env, existing_payload=None):
    supplied = settings.get("secrets", {})
    if not isinstance(supplied, dict) or set(supplied) - SECRET_KEYS:
        raise SetupError("Secret input contains unsupported fields")
    payload = {key: value for key, value in (existing_payload or {}).items() if key in SECRET_KEYS}
    for key in SECRET_KEYS:
        if key not in payload and valid_secret(existing_env.get(key)):
            payload[key] = existing_env[key]
    payload.update({key: value for key, value in settings.get("secrets", {}).items()
                    if key in SECRET_KEYS and value not in ("", None)})
    if settings["identity_mode"] == "gateway":
        payload.pop("FLASK_SECRET_KEY", None)
        payload.pop("FLASK_SECRET_KEY_FALLBACKS", None)
    elif not valid_secret(payload.get("FLASK_SECRET_KEY")):
        payload["FLASK_SECRET_KEY"] = secrets.token_hex(32)
    fallbacks = payload.get("FLASK_SECRET_KEY_FALLBACKS")
    if isinstance(fallbacks, str):
        try:
            payload["FLASK_SECRET_KEY_FALLBACKS"] = json.loads(fallbacks)
        except ValueError:
            raise SetupError("Signing key fallbacks must be a JSON array") from None
    fallbacks = payload.get("FLASK_SECRET_KEY_FALLBACKS", [])
    if not isinstance(fallbacks, list) or len(fallbacks) > 10 or any(
            not isinstance(key, str) or not valid_secret(key) or "\x00" in key or len(key) > 4096
            for key in fallbacks):
        raise SetupError("Signing key fallbacks must contain at most ten valid signing keys")
    for key, value in payload.items():
        if key != "FLASK_SECRET_KEY_FALLBACKS" and (
                not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value):
            raise SetupError("Invalid credential field: " + key)
    if payload.get("TWITTERAPIIO_KEY") and any(char.isspace() for char in payload["TWITTERAPIIO_KEY"]):
        raise SetupError("The provider key must not contain whitespace")
    if settings["secrets_provider"] == "aws_secrets_manager":
        if not valid_secret(payload.get("TWITTERAPIIO_KEY")) or any(
                char.isspace() for char in payload["TWITTERAPIIO_KEY"]):
            raise SetupError("A new AWS runtime secret requires a provider key; alternatively select an existing secret ARN")
        if settings["identity_mode"] != "gateway" and len(payload["FLASK_SECRET_KEY"]) < 32:
            raise SetupError("The browser signing key must have at least 32 characters")
    if bool(payload.get("GEOSERVER_USER")) != bool(payload.get("GEOSERVER_PASSWORD")):
        raise SetupError("GeoServer needs both a username and password")
    if settings.get("geoserver_url") and not (payload.get("GEOSERVER_USER") and payload.get("GEOSERVER_PASSWORD")):
        raise SetupError("A GeoServer URL requires its username and password")
    for value in payload.values():
        if isinstance(value, str):
            env_literal(value)
            REDACTIONS.append(value)
    if settings["secrets_provider"] == "aws_secrets_manager" and len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 65536:
        raise SetupError("Runtime secret JSON exceeds the Secrets Manager 64 KiB limit")
    return payload


def build_source_archive(repo_root, archive_path, exclude_paths=()):
    root = Path(repo_root).resolve()
    private_paths = {Path(path).expanduser().resolve() for path in exclude_paths if path}
    names = []
    with tarfile.open(archive_path, "w:gz") as archive:
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if path.resolve() in private_paths:
                continue
            if rel.parts[0] not in SOURCE_DIRS | SOURCE_FILES:
                continue
            if any(part in EXCLUDED or (part.startswith(".env") or part.endswith(".env")) and part != ".env.example" for part in rel.parts):
                continue
            if path.is_symlink():
                raise SetupError("Deployment source contains a symbolic link: " + str(rel))
            if not path.is_file() or path.suffix.lower() in PRIVATE_SUFFIXES:
                continue
            if path.stat().st_nlink > 1:
                raise SetupError("Deployment source contains a hard-linked file: " + str(rel))
            if path.resolve() == Path(archive_path).resolve():
                continue
            archive.add(path, arcname=rel.as_posix(), recursive=False)
            names.append(rel.as_posix())
    return names


def safe_extract(archive_path, destination):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as archive:
        members = archive.getmembers()
        seen = set()
        # Validate the entire archive before touching any existing source file.
        for member in members:
            rel = PurePosixPath(member.name)
            if rel.is_absolute() or ".." in rel.parts or "\\" in member.name or not (member.isfile() or member.isdir()):
                raise SetupError("Unsafe deployment archive member")
            target = destination.joinpath(*rel.parts)
            if not target.resolve().is_relative_to(destination):
                raise SetupError("Deployment archive escapes destination")
            if member.name in seen or target.is_symlink() or any(
                    parent.is_symlink() for parent in target.parents if parent != destination.parent):
                raise SetupError("Deployment archive contains duplicate or linked paths")
            seen.add(member.name)
        for member in members:
            target = destination.joinpath(*PurePosixPath(member.name).parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)


def compose_argv(s):
    return ["docker", "compose", "-p", s["project_name"], "-f", str(s["compose_file"])]


def gateway_settings(labels):
    if labels.get("traefik.enable") != "true":
        return {}
    result = {"access": "traefik", "traefik_network": labels.get("traefik.docker.network", "traefik")}
    strip_names = {key.split(".")[3] for key in labels
                   if ".middlewares." in key and key.endswith(".stripprefix.prefixes")}
    chain = []
    for key, value in labels.items():
        if key.endswith(".rule") and "Host(" in value:
            match = re.search("Host" + re.escape("(" + chr(96)) + "([^" + chr(96) + "]+)", value)
            if match:
                result["domain"] = match.group(1)
        if key.endswith(".stripprefix.prefixes"):
            result["base_path"] = value.split(",")[0]
        if key.endswith(".entrypoints"):
            result["entrypoint"] = value.split(",")[0]
        if key.endswith(".tls.certresolver"):
            result["certresolver"] = value
        if ".routers." in key and key.endswith(".middlewares"):
            chain.extend(mid for mid in value.split(",") if mid.split("@")[0] not in strip_names)
    result["gateway_middlewares"] = ",".join(dict.fromkeys(chain))
    return result


def existing_installation(runner, project_name=None):
    command = ["docker", "ps", "-a", "--filter", "label=com.docker.compose.service=tweetmapper-backend"]
    if project_name:
        command += ["--filter", "label=com.docker.compose.project=" + project_name]
    result = runner.run(command + ["--format", "{{.ID}}"],
                        capture=True, check=False)
    if result.returncode:
        return None
    ids = result.stdout.split()
    if len(ids) > 1:
        raise SetupError("Multiple TweetMapper installations exist; supply project_name and volume_name in --config")
    if not ids:
        return None
    item = json.loads(runner.run(["docker", "inspect", ids[0]], capture=True).stdout)[0]
    mounts = [m for m in item["Mounts"] if m["Destination"] == "/data"]
    if len(mounts) != 1 or mounts[0]["Type"] != "volume":
        raise SetupError("Existing /data is not a named Docker volume; configure bind_data_dir explicitly")
    runtime = dict(value.split("=", 1) for value in item["Config"].get("Env", []) if "=" in value)
    allowed = set(parse_env((ROOT / ".env.example").read_text()))
    found = {"project_name": item["Config"]["Labels"]["com.docker.compose.project"],
             "volume_name": mounts[0]["Name"],
             "_runtime_env": {key: value for key, value in runtime.items() if key in allowed}}
    for key, variable in (("identity_mode", "TWEETMAPPER_IDENTITY_MODE"),
                          ("identity_header", "TWEETMAPPER_IDENTITY_HEADER"),
                          ("admin_actors", "TWEETMAPPER_ADMIN_ACTORS"),
                          ("secrets_provider", "TWEETMAPPER_SECRETS_PROVIDER"),
                          ("secret_arn", "TWEETMAPPER_AWS_SECRET_ID"), ("region", "AWS_REGION"),
                          ("geoserver_url", "GEOSERVER_URL")):
        if runtime.get(variable):
            found[key] = runtime[variable]
    front = runner.run(["docker", "ps", "-a", "-q", "--filter",
        "label=com.docker.compose.project=" + found["project_name"], "--filter",
        "label=com.docker.compose.service=tweetmapper-frontend"], capture=True)
    if front.stdout.split():
        frontend = json.loads(runner.run(["docker", "inspect", front.stdout.split()[0]], capture=True).stdout)[0]
        found.update(gateway_settings(frontend["Config"].get("Labels") or {}))
    return found


IDLE_CHECK = """
import http.cookiejar,json,os,urllib.request
client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
header=os.getenv('TWEETMAPPER_IDENTITY_HEADER','')
headers={header:'service:setup-check'} if header else {}
def read(path):
 return json.load(client.open(urllib.request.Request('http://127.0.0.1:5000'+path,headers=headers),timeout=20))
ops=read('/api/operations/status')['status']
auto=read('/api/automation/status')['status']
projects=read('/api/projects')['projects']
active=sum(bool(read('/api/streaming/'+p['key']+'/status')['active']) for p in projects)
jobs=[j for j in ops['jobs'] if j.get('status') in ('pending','queued','running','cancelling') or j.get('worker_active')]
queue=sum(v for k,v in ops['queue'].items() if k in ('queued','dispatching','running'))
pending=ops['providers']['twitter_stream_cleanup']
assert not (active or jobs or queue or auto['enabled_policies'] or auto['queued'] or auto['running'] or any(pending.values())), 'Stop active work, disable Autopilot policies and reconcile stream rules before setup'
print('Existing installation is idle')
"""


def ensure_idle(runner, settings):
    result = runner.run(["docker", "ps", "-q", "--filter",
        "label=com.docker.compose.project=" + settings["project_name"], "--filter",
        "label=com.docker.compose.service=tweetmapper-backend"], capture=True)
    for identifier in result.stdout.split():
        runner.run(["docker", "exec", identifier, "python", "-c", IDLE_CHECK], capture=True)


VOLUME_GATE = r"""
import json,os,sqlite3,sys,time
from pathlib import Path
root=Path('/data/projects');root.mkdir(parents=True,exist_ok=True)
path=root/'.execution-paused.json'
action,token=sys.argv[1:3]
def idle():
 database=root/'.control.sqlite3'
 if database.exists():
  with sqlite3.connect('file:'+str(database)+'?mode=ro',uri=True,timeout=10) as connection:
   names={row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
   queries={
    'automation_policies':"SELECT COUNT(*) FROM automation_policies WHERE enabled=1",
    'automation_runs':"SELECT COUNT(*) FROM automation_runs WHERE state IN ('queued','running','dispatching','cancelling','uncertain')",
    'durable_tasks':"SELECT COUNT(*) FROM durable_tasks WHERE state IN ('queued','running','dispatching')",
    'stream_owned_rules':"SELECT COUNT(*) FROM stream_owned_rules WHERE state<>'deleted'"}
   for name,query in queries.items():
    if name in names and connection.execute(query).fetchone()[0]:
     raise RuntimeError('Disable Autopilot and reconcile pending work/provider rules before setup')
 for file in root.glob('*/jobs/*.json'):
  item=json.loads(file.read_text())
  if item.get('status') in ('pending','queued','running','cancelling') or item.get('worker_active'):
   raise RuntimeError('Reconcile unfinished collection jobs before setup')
if action=='check':
 idle()
elif action=='acquire':
 idle()
 if path.exists():
  old=json.loads(path.read_text())
  if old.get('setup_token'):
   raise RuntimeError('Another setup maintenance hold exists; reconcile it before continuing')
  print(json.dumps({'owned':False}))
 else:
  with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as stream:
   json.dump({'reason':'Setup maintenance','setup_token':token,'created_at':time.time()},stream)
  print(json.dumps({'owned':True}))
elif action=='release':
 if path.exists() and json.loads(path.read_text()).get('setup_token')==token:
  idle()
  path.unlink()
"""


def volume_command(runner, s, action, token):
    return runner.run(["docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--entrypoint", "python", "-v", s["volume_name"] + ":/data",
        s.get("_maintenance_image", s["project_name"] + "-tweetmapper-backend:setup"),
        "-c", VOLUME_GATE, action, token], capture=True)


def ensure_maintenance_layout(runtime):
    """Canonical idle/backup checks must inspect the stores the app uses."""
    expected = {"TWEETMAPPER_PROJECTS_DIR": "/data/projects",
                "TWEETMAPPER_ARCHIVE_DIR": "/data/archive", "UPLOAD_FOLDER": "/data/uploads",
                "TWEETMAPPER_CONTROL_DB": "/data/projects/.control.sqlite3"}
    if any(runtime.get(key) and runtime[key] != value for key, value in expected.items()):
        raise SetupError("Nonstandard evidence/control-store paths require an explicit data migration before managed maintenance; retain the existing installation")


@contextmanager
def volume_operation_lock(runner, s, operation="setup"):
    """Serialize setup with backup/restore on the same Docker data volume."""
    digest = hashlib.sha256(s["volume_name"].encode()).hexdigest()[:24]
    name = "tweetmapper-storage-lock-" + digest
    image = s.get("_maintenance_image", s["project_name"] + "-tweetmapper-backend:setup")
    result = runner.run(["docker", "create", "--pull=never", "--name", name,
        "--label", "tweetmapper.storage-volume=" + s["volume_name"],
        "--label", "tweetmapper.storage-operation=" + operation,
        "--network", "none", "--read-only", "--cap-drop", "ALL", "--user", "10001:10001",
        "--entrypoint", "/bin/sh", image, "-c", "exit 0"], capture=True, check=False)
    if result.returncode:
        raise SetupError("Cannot acquire the volume operation lock " + name +
                         "; another setup/storage operation may be running. Verify its operator before removing any stale lock.")
    identifier = result.stdout.strip()
    if not re.fullmatch(r"[a-f0-9]{64}", identifier):
        raise SetupError("Docker did not return a valid operation-lock ID; inspect " + name + " before retrying")
    try:
        yield identifier
    finally:
        # Removing by the ID returned by our own create cannot remove a newer
        # operation's lock if somebody replaced the named container meanwhile.
        released = runner.run(["docker", "rm", identifier], capture=True, check=False)
        if released.returncode:
            raise SetupError("Could not release the owned volume operation lock " + identifier +
                             "; inspect it before another setup/storage operation")


@contextmanager
def maintenance_hold(runner, s):
    """Fence new execution between final idle validation and container replacement."""
    with volume_operation_lock(runner, s) as identifier:
        with _execution_maintenance_hold(runner, s):
            yield identifier


@contextmanager
def _execution_maintenance_hold(runner, s):
    ensure_idle(runner, s)
    containers = runner.run(["docker", "ps", "-a", "-q", "--filter",
        "label=com.docker.compose.project=" + s["project_name"], "--filter",
        "label=com.docker.compose.service=tweetmapper-backend"], capture=True)
    for identifier in containers.stdout.split():
        item = json.loads(runner.run(["docker", "inspect", identifier], capture=True).stdout)[0]
        mounts = [mount for mount in item["Mounts"] if mount["Destination"] == "/data"]
        if len(mounts) != 1 or mounts[0].get("Name") != s["volume_name"]:
            raise SetupError("The configured volume differs from the existing app's /data volume; reuse its exact volume name")
        runtime = dict(value.split("=", 1) for value in item["Config"].get("Env", []) if "=" in value)
        ensure_maintenance_layout(runtime)
        proposed = s.get("_proposed_env")
        if proposed is None:
            env_path = Path(s.get("env_file", ""))
            proposed = parse_env(env_path.read_text()) if env_path.is_file() else {}
        if valid_secret(runtime.get("FLASK_SECRET_KEY")) and proposed.get("TWEETMAPPER_SECRETS_PROVIDER", "environment") == "environment" and proposed.get("TWEETMAPPER_IDENTITY_MODE") != "gateway":
            old_key = runtime["FLASK_SECRET_KEY"]
            try:
                fallbacks = json.loads(proposed.get("FLASK_SECRET_KEY_FALLBACKS", "[]"))
            except ValueError:
                fallbacks = []
            if proposed.get("FLASK_SECRET_KEY") != old_key and old_key not in fallbacks and not s.get("change_identity"):
                raise SetupError("The existing signing key would change; retain it or a fallback key before restarting")
    image = s.get("_maintenance_image", s["project_name"] + "-tweetmapper-backend:setup")
    runner.run(["docker", "image", "inspect", image], capture=True)
    found = runner.run(["docker", "volume", "inspect", s["volume_name"]], capture=True, check=False)
    if found.returncode:
        command = ["docker", "volume", "create", "--label", "com.docker.compose.project=" + s["project_name"],
                   "--label", "com.docker.compose.volume=tweetmapper-data"]
        if s.get("bind_data_dir"):
            command += ["--opt", "type=none", "--opt", "o=bind", "--opt", "device=" + s["bind_data_dir"]]
        runner.run(command + [s["volume_name"]], capture=True)
    else:
        volume = json.loads(found.stdout)[0]
        owner = (volume.get("Labels") or {}).get("com.docker.compose.project")
        if owner and owner != s["project_name"]:
            raise SetupError("The selected volume belongs to another Compose project")
        actual = volume.get("Options") or {}
        if actual.get("device", "") != s.get("bind_data_dir", ""):
            raise SetupError("The existing data volume has different mount options; select it explicitly or restore into a new volume")
    token = uuid.uuid4().hex
    acquired = volume_command(runner, s, "acquire", token)
    owned = json.loads(acquired.stdout)["owned"]
    try:
        ensure_idle(runner, s)
        yield
    finally:
        if owned:
            try:
                volume_command(runner, s, "release", token)
            except SetupError:
                raise SetupError("Setup left an execution hold because work needs review. Use the storage recovery instructions to reconcile and resume.") from None


def ensure_docker(runner, install=False):
    present = shutil.which("docker") is not None
    if not present and install:
        if platform.system() == "Darwin" and shutil.which("brew"):
            runner.run(["brew", "install", "--cask", "docker"])
            runner.run(["open", "-a", "Docker"])
            raise SetupError("Finish Docker Desktop's first-run setup, then run this script again")
        if platform.system() != "Linux":
            raise SetupError("Install/start Docker Desktop, then rerun: https://docs.docker.com/get-started/get-docker/")
        install_linux_docker(runner)
        present = True
    if not present:
        raise SetupError("Docker is missing. Install Docker Desktop, or choose automatic Docker installation on Linux")
    runner.run(["docker", "info"], capture=True)
    version = runner.run(["docker", "compose", "version", "--short"], capture=True, check=False)
    if version.returncode:
        if install and platform.system() == "Linux":
            install_compose(runner)
        else:
            raise SetupError("The Docker Compose plugin is required; https://docs.docker.com/compose/install/")
    else:
        match = re.search(r"(\d+)\.(\d+)", version.stdout)
        if not match or tuple(map(int, match.groups())) < (2, 20):
            raise SetupError("Docker Compose 2.20 or newer is required; update Docker Desktop or the Compose plugin")
    # AL2023's Docker RPM can include Buildx 0.12 even when a current Compose
    # plugin is installed. Compose's build path requires Buildx >= 0.17.
    def buildx_ready():
        result = runner.run(["docker", "buildx", "version"], capture=True, check=False)
        match = re.search(r"\bv?(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.-]+)?", result.stdout or "")
        if result.returncode or not match:
            return False
        version = tuple(map(int, match.groups()[:3]))
        return version > (0, 17, 0) or (version == (0, 17, 0) and not match.group(4))
    if not buildx_ready():
        if install and platform.system() == "Linux":
            install_buildx(runner)
            if not buildx_ready():
                raise SetupError("Docker Buildx 0.17 or newer is still unavailable; remove an older user-level plugin that shadows /usr/local/lib/docker/cli-plugins/docker-buildx")
        else:
            raise SetupError("Docker Buildx 0.17 or newer is required; update Docker Desktop or enable automatic Docker/Compose installation on Linux")


def download(url, path):
    with urllib.request.urlopen(url, timeout=60) as response, Path(path).open("wb") as output:
        shutil.copyfileobj(response, output)


def privileged(runner, argv, **kwargs):
    prefix = [] if hasattr(os, "geteuid") and os.geteuid() == 0 else ["sudo"]
    return runner.run(prefix + list(argv), **kwargs)


def install_compose(runner):
    machine = {"aarch64": "aarch64", "arm64": "aarch64", "x86_64": "x86_64"}.get(platform.machine())
    if not machine:
        raise SetupError("Unsupported Docker Compose architecture")
    filename = "docker-compose-linux-" + machine
    base = f"https://github.com/docker/compose/releases/download/{COMPOSE_VERSION}/"
    with tempfile.TemporaryDirectory(prefix="tweetmapper-compose-") as directory:
        binary, checksum = Path(directory) / filename, Path(directory) / "checksum"
        download(base + filename, binary)
        download(base + filename + ".sha256", checksum)
        expected = checksum.read_text().split()[0]
        if hashlib.sha256(binary.read_bytes()).hexdigest() != expected:
            raise SetupError("Docker Compose checksum mismatch")
        privileged(runner, ["install", "-d", "-m", "0755", "/usr/local/lib/docker/cli-plugins"])
        privileged(runner, ["install", "-m", "0755", str(binary),
                            "/usr/local/lib/docker/cli-plugins/docker-compose"])


def install_buildx(runner):
    """Install a verified local override without changing RPM/apt-owned files."""
    machine = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    if not machine:
        raise SetupError("Unsupported Docker Buildx architecture")
    filename = f"buildx-{BUILDX_VERSION}.linux-{machine}"
    base = f"https://github.com/docker/buildx/releases/download/{BUILDX_VERSION}/"
    with tempfile.TemporaryDirectory(prefix="tweetmapper-buildx-") as directory:
        binary, checksum = Path(directory) / filename, Path(directory) / "checksums.txt"
        download(base + filename, binary)
        download(base + "checksums.txt", checksum)
        matches = []
        for line in checksum.read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].lstrip("*") == filename and re.fullmatch(r"[A-Fa-f0-9]{64}", parts[0]):
                matches.append(parts[0].lower())
        if len(matches) != 1 or hashlib.sha256(binary.read_bytes()).hexdigest() != matches[0]:
            raise SetupError("Docker Buildx checksum mismatch or missing exact release asset")
        privileged(runner, ["install", "-d", "-m", "0755", "/usr/local/lib/docker/cli-plugins"])
        privileged(runner, ["install", "-m", "0755", str(binary),
                            "/usr/local/lib/docker/cli-plugins/docker-buildx"])


def install_linux_docker(runner):
    release = parse_env(Path("/etc/os-release").read_text())
    distro = release.get("ID")
    if distro == "amzn" and release.get("VERSION_ID", "").startswith("2023"):
        privileged(runner, ["dnf", "install", "-y", "docker"])
    elif distro in ("ubuntu", "debian"):
        privileged(runner, ["apt-get", "update"])
        privileged(runner, ["apt-get", "install", "-y", "ca-certificates", "curl"])
        privileged(runner, ["install", "-m", "0755", "-d", "/etc/apt/keyrings"])
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "docker.asc"
            download(f"https://download.docker.com/linux/{distro}/gpg", key)
            privileged(runner, ["install", "-m", "0644", str(key), "/etc/apt/keyrings/docker.asc"])
            arch = runner.run(["dpkg", "--print-architecture"], capture=True).stdout.strip()
            codename = release.get("UBUNTU_CODENAME") or release.get("VERSION_CODENAME")
            if not re.fullmatch(r"[a-z0-9-]+", codename or ""):
                raise SetupError("Cannot determine the Linux distribution release")
            repository = f"deb [arch={arch} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/{distro} {codename} stable\n"
            privileged(runner, ["tee", "/etc/apt/sources.list.d/docker.list"], input_data=repository, capture=True)
        privileged(runner, ["apt-get", "update"])
        privileged(runner, ["apt-get", "install", "-y", "docker-ce", "docker-ce-cli", "containerd.io",
                            "docker-buildx-plugin", "docker-compose-plugin"])
    else:
        raise SetupError("Automatic Docker installation supports Ubuntu, Debian and Amazon Linux 2023")
    privileged(runner, ["systemctl", "daemon-reload"])
    privileged(runner, ["systemctl", "enable", "--now", "docker"])
    # No docker-group change: rerun as root/sudo if this account lacks access.
    if runner.run(["docker", "compose", "version"], capture=True, check=False).returncode:
        install_compose(runner)


def configure_host(s, runner, configure_only=False):
    output = private_dir(s["output_dir"])
    env_file = Path(s["env_file"])
    source_env = Path(s["source_env_file"]) if s.get("source_env_file") else ROOT / ".env.example"
    previous = env_file.read_text() if env_file.exists() else source_env.read_text()
    if not env_file.exists() and s.get("_runtime_env"):
        previous = render_env(previous, s["_runtime_env"])
    existing = parse_env(previous)
    existing.update(s.get("_runtime_env", {}))
    if not configure_only:
        ensure_docker(runner, s["install_docker"])
        ensure_idle(runner, s)
        found = existing_installation(runner, s["project_name"])
        if found:
            if found["volume_name"] != s["volume_name"]:
                raise SetupError("Reuse the existing installation's exact data volume")
            existing.update(found["_runtime_env"])
            if not env_file.exists():
                previous = render_env(previous, found["_runtime_env"])
                provided = set(s.get("_provided_fields", s))
                for key, value in found.items():
                    if not key.startswith("_") and key not in provided:
                        s[key] = value
                s = validate_settings(s)
    if s.get("require_data_mount") and not os.path.ismount(s.get("bind_data_dir", "")):
        raise SetupError("The retained EBS data volume is not mounted; refusing to write on the root disk")
    if s.get("bind_data_dir") and not configure_only:
        privileged(runner, ["mkdir", "-p", s["bind_data_dir"]])
    updates = {
        "TWEETMAPPER_SECRETS_PROVIDER": s["secrets_provider"],
        "TWEETMAPPER_IDENTITY_MODE": s["identity_mode"],
        "TWEETMAPPER_IDENTITY_HEADER": s["identity_header"],
        "TWEETMAPPER_ADMIN_ACTORS": s["admin_actors"],
        "FLASK_DEBUG": "false", "GEOSERVER_URL": s.get("geoserver_url", ""),
        "TRUSTED_PROXY_COUNT": str(s.get("trusted_proxy_count", 2 if s["access"] == "traefik" else 1)),
    }
    removals = set()
    if s["secrets_provider"] == "aws_secrets_manager":
        updates.update(TWEETMAPPER_AWS_SECRET_ID=s["secret_arn"], AWS_REGION=s["region"],
                       AWS_DEFAULT_REGION=s["region"])
        removals |= SECRET_KEYS | STATIC_AWS_KEYS
    else:
        if existing.get("TWEETMAPPER_SECRETS_PROVIDER") == "aws_secrets_manager" and s["identity_mode"] != "gateway" and not s.get("secrets", {}).get("FLASK_SECRET_KEY"):
            raise SetupError("Moving browser identity from AWS requires the existing signing key; provide it explicitly to retain analyst ownership")
        payload = secret_payload(s, existing)
        updates.update({key: json.dumps(value) if isinstance(value, list) else value
                        for key, value in payload.items()})
        if s["identity_mode"] == "gateway":
            removals |= {"FLASK_SECRET_KEY", "FLASK_SECRET_KEY_FALLBACKS"}
    if "geoserver_url" not in s:
        updates["GEOSERVER_URL"] = existing.get("GEOSERVER_URL", "")
    proposed = render_env(previous, updates, removals)
    s["_proposed_env"] = parse_env(proposed)
    compose_file = output / "compose.json"
    s["compose_file"] = str(compose_file)
    # Validate staged files and required gateway resources before publishing
    # configuration. A failed preflight leaves the previous files intact.
    with tempfile.TemporaryDirectory(prefix="preflight-", dir=output) as staging:
        stage_env, stage_compose = Path(staging) / "runtime.env", Path(staging) / "compose.json"
        write_private(stage_env, proposed)
        write_private(stage_compose, json.dumps(compose_document(s, ROOT, stage_env), indent=2))
        stage_settings = {**s, "compose_file": str(stage_compose)}
        if not configure_only:
            if s["access"] == "traefik":
                runner.run(["docker", "network", "inspect", s["traefik_network"]], capture=True)
            runner.run(compose_argv(stage_settings) + ["config", "--quiet"])
            print("Building TweetMapper images...")
            runner.run(compose_argv(stage_settings) + ["build"])
        def publish():
            if env_file.exists():
                write_private(output / ("environment-" + str(time.time_ns()) + ".backup"), previous)
            write_private(env_file, proposed)
            write_private(compose_file, json.dumps(compose_document(s, ROOT, env_file), indent=2) + "\n")
            save_settings(s)
        if configure_only:
            publish()
        else:
            with maintenance_hold(runner, s):
                publish()
                runner.run(compose_argv(s) + ["up", "-d", "--wait", "--wait-timeout", "600"])
                show_health(s, runner)
    if configure_only:
        print("Configuration saved. Start with: " + command_hint(s, "start"))
        return
    print("Open " + app_url(s))
    print("Status: " + command_hint(s, "status"))
    print("Stop:   " + command_hint(s, "stop"))


def app_url(s):
    return "https://" + s["domain"] + s["base_path"] + "/" if s["access"] == "traefik" else f"http://localhost:{s['port']}/"


def command_hint(s, action):
    return shlex.join(["python3", str(ROOT / "setup.py"), "--config",
                       str(Path(s["output_dir"]) / "settings.json"), "--action", action, "--yes"])


def save_settings(s):
    public = {key: value for key, value in s.items() if key != "secrets" and key not in SECRET_KEYS
              and not key.startswith("_") and key != "source_env_file"}
    write_private(Path(s["output_dir"]) / "settings.json", json.dumps(public, indent=2) + "\n")


def show_health(s, runner):
    code = ("import json,urllib.request;d=json.load(urllib.request.urlopen("
            "'http://127.0.0.1:5000/health',timeout=15));"
            "print(json.dumps({k:d.get(k) for k in ('status','twitter_api_configured','identity_mode','secrets_provider')}))")
    result = runner.run(compose_argv(s) + ["exec", "-T", "tweetmapper-backend", "python", "-c", code], capture=True)
    health = json.loads(result.stdout)
    if health.get("status") not in ("ok", "degraded"):
        raise SetupError("Backend health validation failed")
    print("Application healthy." if health.get("status") == "ok" else
          "Application ready; tweet collection is disabled until a provider key is configured.")
    print("Setup makes no provider search requests. Keep automation policies disabled during installation.")


def ask(label, default="", secret=False):
    if not sys.stdin.isatty():
        raise SetupError("Interactive setup needs a terminal; use --config and --yes for automation")
    suffix = " [keep existing]" if secret and default else f" [{default}]" if default else ""
    value = getpass.getpass(label + suffix + ": ") if secret else input(label + suffix + ": ")
    return (value if secret else value.strip()) or default


def choose(label, options, default=0):
    print("\n" + label)
    for index, option in enumerate(options, 1):
        print(f"  {index}. {option}")
    value = ask("Choose", str(default + 1))
    if not value.isdigit() or not 1 <= int(value) <= len(options):
        raise SetupError("Choose one of the displayed numbers")
    return int(value) - 1


def yes(label, default=False):
    value = ask(label + " (yes/no)", "yes" if default else "no").lower()
    if value not in ("yes", "no", "y", "n"):
        raise SetupError("Answer yes or no")
    return value in ("yes", "y")


def collect_settings(s, runner):
    s = copy.deepcopy(s)
    prior_mode = s.get("mode")
    if not s.get("_mode_explicit"):
        selected = ("local", "aws-new", "aws-existing", "aws-host")[choose(
            "Where would you like to set up TweetMapper?",
            ["This computer (Docker)", "AWS: create a new EC2 deployment",
             "AWS: configure an existing EC2 instance over SSH", "This EC2 host (already connected)"],
            MODES.index(prior_mode) if prior_mode in MODES else 0)]
        if prior_mode and selected != prior_mode:
            s = {"mode": selected, "output_dir": s["output_dir"], "_interactive": True}
        else:
            s["mode"] = selected
    mode = s["mode"]
    if mode in ("local", "aws-host"):
        s = hydrate_settings(s)
    if mode == "local" and not s.get("project_name") and shutil.which("docker"):
        found = existing_installation(runner)
        if found:
            print(f"Existing installation: {found['project_name']} / volume {found['volume_name']}")
            s.update(found)
    s["project_name"] = ask("Docker project name", s.get("project_name", "tweetmapper"))
    s.setdefault("volume_name", s["project_name"] + "_tweetmapper-data")
    s["port"] = int(ask("Local/tunnel port", str(s.get("port", 9000))))
    s["access"] = ("tunnel", "traefik")[choose("How will you access the app?",
        ["Loopback address / SSH tunnel", "Existing authenticated Traefik gateway"],
        1 if s.get("access") == "traefik" else 0)]
    if s["access"] == "traefik":
        s["domain"] = ask("App hostname (no scheme)", s.get("domain", ""))
        s["base_path"] = ask("URL path (use / for root)", s.get("base_path") or "/").rstrip("/")
        s["traefik_network"] = ask("Existing Traefik Docker network", s.get("traefik_network", "traefik"))
        s["entrypoint"] = ask("Traefik TLS entrypoint", s.get("entrypoint", "websecure"))
        resolver = ask("Traefik certificate resolver (- uses an existing/default certificate)", s.get("certresolver") or "-")
        s["certresolver"] = "" if resolver == "-" else resolver
        s["gateway_middlewares"] = ask("Existing authentication/gateway middleware names (optional, comma separated)",
                                       s.get("gateway_middlewares", ""))
        choices = ["Signed browser profiles", "Trusted gateway principal (no Flask signing key)"]
        modes = ["browser", "gateway"]
        if s.get("identity_mode") == "auto":
            choices.insert(0, "Keep current automatic identity configuration")
            modes.insert(0, "auto")
        s["identity_mode"] = modes[choose("Analyst identity", choices,
            modes.index(s.get("identity_mode", "browser")))]
        if s["identity_mode"] == "gateway":
            s["identity_header"] = ask("Header overwritten by the authenticated gateway", s.get("identity_header", ""))
        elif s["identity_mode"] == "browser":
            s["identity_header"] = ""
    else:
        s.setdefault("identity_mode", "browser")
        if s["identity_mode"] == "gateway":
            s["identity_mode"], s["identity_header"] = "browser", ""
    s["admin_actors"] = ask("Administrator principal/actor IDs (comma separated, optional)", s.get("admin_actors", ""))
    env_path = Path(s.get("env_file") or ("/etc/tweetmapper/.env" if mode == "aws-host" else ROOT / ".env"))
    old = parse_env(env_path.read_text()) if env_path.exists() and mode != "aws-existing" else {}
    old.update(s.get("_runtime_env", {}))
    if mode == "local":
        s.setdefault("secrets_provider", "environment")
    else:
        s["secrets_provider"] = "aws_secrets_manager"
    if mode != "local":
        s["region"] = ask("AWS region", s.get("region") or os.getenv("AWS_REGION") or "us-east-1")
        s["secret_arn"] = ask("Runtime secret ARN (required on this host)" if mode == "aws-host" else
                              "Existing runtime secret ARN (blank to create one)", s.get("secret_arn", ""))
        if mode == "aws-host" and not s["secret_arn"]:
            raise SetupError("On-host configuration needs a provisioned runtime secret and instance role; use aws-existing from your workstation to provision them")
    if not s.get("secret_arn") and mode != "aws-existing":
        s.setdefault("secrets", {})
        key = ask("twitterapi.io key" + (" (blank enables local read-only use)" if mode == "local" else ""),
                  old.get("TWITTERAPIIO_KEY", "") if valid_secret(old.get("TWITTERAPIIO_KEY")) else "", secret=True)
        if key:
            s["secrets"]["TWITTERAPIIO_KEY"] = key
        if yes("Configure an existing GeoServer connection", bool(s.get("geoserver_url") or old.get("GEOSERVER_URL"))):
            s["geoserver_url"] = ask("GeoServer service root URL", s.get("geoserver_url") or old.get("GEOSERVER_URL", ""))
            s["secrets"]["GEOSERVER_USER"] = ask("GeoServer username", old.get("GEOSERVER_USER", ""))
            s["secrets"]["GEOSERVER_PASSWORD"] = ask("GeoServer password", old.get("GEOSERVER_PASSWORD", ""), secret=True)
    else:
        s["geoserver_url"] = ask("GeoServer service root URL (optional)", s.get("geoserver_url", ""))
    if mode in ("aws-new", "aws-existing"):
        s["stack_name"] = ask("CloudFormation stack name", s.get("stack_name", s["project_name"] + "-runtime"))
        s["kms_key_arn"] = ask("Customer KMS key ARN (optional)", s.get("kms_key_arn", ""))
        s["app_dir"] = ask("EC2 installation directory", s.get("app_dir", "/opt/tweetmapper"))
        if mode == "aws-new":
            s["ssh_cidr"] = ask("Your public IPv4/CIDR for SSH, e.g. 203.0.113.10/32", s.get("ssh_cidr", ""))
            s["instance_type"] = ask("EC2 instance type", s.get("instance_type", "t3.large"))
            s["data_volume_size"] = int(ask("Retained data disk size in GiB", str(s.get("data_volume_size", 60))))
            s["key_name"] = ask("Existing EC2 key-pair name (blank creates one)", s.get("key_name", ""))
        else:
            s["instance_id"] = ask("EC2 instance ID", s.get("instance_id", ""))
            s["ssh_host"] = ask("SSH hostname/IP/SSH config alias (blank uses EC2 address)", s.get("ssh_host", ""))
        s["ssh_user"] = ask("SSH username", s.get("ssh_user", "ec2-user" if mode == "aws-new" else "ubuntu"))
        s["ssh_key"] = ask("Private key path (blank uses SSH agent, or newly created key)", s.get("ssh_key", ""))
    s["install_docker"] = yes("Install Docker/Compose if missing (supported operating systems)", s.get("install_docker", True))
    return s


def aws_json(runner, s, *arguments, check=True):
    result = runner.run(["aws", "--region", s["region"], "--output", "json", *arguments],
                        capture=True, check=check)
    if result.returncode:
        if arguments[:2] == ("cloudformation", "describe-stacks") and "does not exist" in (result.stderr or "").lower():
            return None
        raise SetupError(redact("AWS inspection failed: " + (result.stderr or "check CLI permissions and connectivity")))
    try:
        return json.loads(result.stdout or "{}")
    except ValueError:
        raise SetupError("AWS CLI returned invalid JSON") from None


REMOTE_PROBE = r"""
import json,pathlib,subprocess,re
path=pathlib.Path('/etc/tweetmapper/.env')
text=path.read_text() if path.exists() else ''
result={'env_text':text,'runtime_env':{}}
result['require_data_mount']=pathlib.Path('/var/lib/tweetmapper/data-volume-ready').exists()
try:
 ids=subprocess.check_output(['docker','ps','-a','--filter','label=com.docker.compose.service=tweetmapper-backend','--format','{{.ID}}'],text=True).split()
 if len(ids)>1:
  raise RuntimeError('Multiple remote TweetMapper installations require an explicit migration')
 if ids:
  item=json.loads(subprocess.check_output(['docker','inspect',ids[0]],text=True))[0]
  mount=next(m for m in item['Mounts'] if m['Destination']=='/data')
  if mount['Type']!='volume':
   raise RuntimeError('The existing installation uses an unmanaged bind mount')
  result.update(project_name=item['Config']['Labels']['com.docker.compose.project'],volume_name=mount['Name'])
  result['runtime_env']=dict(value.split('=',1) for value in item['Config'].get('Env',[]) if '=' in value)
  volume=json.loads(subprocess.check_output(['docker','volume','inspect',mount['Name']],text=True))[0]
  result['bind_data_dir']=(volume.get('Options') or {}).get('device','')
  front=subprocess.check_output(['docker','ps','-a','--filter','label=com.docker.compose.project='+result['project_name'],'--filter','label=com.docker.compose.service=tweetmapper-frontend','--format','{{.ID}}'],text=True).split()
  if front:
   labels=json.loads(subprocess.check_output(['docker','inspect',front[0]],text=True))[0]['Config'].get('Labels') or {}
   if labels.get('traefik.enable')=='true':
    result['access']='traefik'
    result['traefik_network']=labels.get('traefik.docker.network','traefik')
    for key,value in labels.items():
     if key.endswith('.rule') and 'Host(' in value:
      match=re.search('Host'+re.escape('('+chr(96))+'([^'+chr(96)+']+)',value)
      if match: result['domain']=match.group(1)
     if key.endswith('.stripprefix.prefixes'): result['base_path']=value.split(',')[0]
     if key.endswith('.entrypoints'): result['entrypoint']=value.split(',')[0]
     if key.endswith('.tls.certresolver'): result['certresolver']=value
    strip_names={key.split('.')[3] for key in labels if '.middlewares.' in key and key.endswith('.stripprefix.prefixes')}
    chain=[]
    for key,value in labels.items():
     if '.routers.' in key and key.endswith('.middlewares'):
      chain.extend(mid for mid in value.split(',') if mid.split('@')[0] not in strip_names)
    result['gateway_middlewares']=','.join(dict.fromkeys(chain))
except FileNotFoundError:
 pass
print(json.dumps(result))
"""


def prepare_existing_aws(s, runner):
    """Read/adopt the target before creating secrets or changing AWS resources."""
    if not shutil.which("aws") or not shutil.which("ssh"):
        raise SetupError("Existing EC2 setup requires AWS CLI credentials and OpenSSH")
    details = aws_json(runner, s, "ec2", "describe-instances", "--instance-ids", s["instance_id"])
    instance = details["Reservations"][0]["Instances"][0]
    if instance["State"]["Name"] != "running":
        raise SetupError("The existing EC2 instance must be running")
    if instance.get("Platform") == "windows":
        raise SetupError("AWS setup supports Linux EC2 hosts")
    s["ssh_host"] = s.get("ssh_host") or instance.get("PublicDnsName") or instance.get("PublicIpAddress") or instance.get("PrivateIpAddress")
    # No private local configuration is used as a substitute for remote state.
    result = runner.run(ssh_argv(s) + [shlex.join(["sudo", "python3", "-c", REMOTE_PROBE])], capture=True)
    try:
        probe = json.loads(result.stdout)
    except ValueError:
        raise SetupError("Could not read the existing remote configuration") from None
    old = parse_env(probe.get("env_text", ""))
    allowed = set(parse_env((ROOT / ".env.example").read_text()))
    old.update({key: value for key, value in probe.get("runtime_env", {}).items() if key in allowed})
    for key in SECRET_KEYS:
        if old.get(key):
            REDACTIONS.append(str(old[key]))
    s["_remote_env"] = old
    s["_remote_env_text"] = render_env(probe.get("env_text", ""), old)
    for key in ("project_name", "volume_name", "bind_data_dir", "require_data_mount"):
        if key in probe:
            s[key] = probe[key]
    if probe.get("project_name"):
        print("Adopting remote project " + s["project_name"] + " and its existing data volume")
    if probe.get("access") and not s.get("change_access"):
        if not s.get("_interactive") or yes("Keep the target's existing gateway route", True):
            for key in ("access", "domain", "base_path", "traefik_network", "entrypoint", "certresolver", "gateway_middlewares"):
                if key in probe:
                    s[key] = probe[key]
    for key, variable in (("identity_mode", "TWEETMAPPER_IDENTITY_MODE"),
                          ("identity_header", "TWEETMAPPER_IDENTITY_HEADER"),
                          ("admin_actors", "TWEETMAPPER_ADMIN_ACTORS")):
        if old.get(variable) and not s.get("change_identity"):
            s[key] = old[variable]
    if old.get("TWEETMAPPER_SECRETS_PROVIDER") == "aws_secrets_manager":
        old_arn = old.get("TWEETMAPPER_AWS_SECRET_ID")
        if s.get("secret_arn") and s["secret_arn"] != old_arn and s["identity_mode"] != "gateway":
            raise SetupError("Reuse the target's runtime secret to preserve browser identities; migrate signing keys explicitly")
        s["secret_arn"] = s.get("secret_arn") or old_arn
    elif s.get("secret_arn") and s["identity_mode"] != "gateway" and valid_secret(old.get("FLASK_SECRET_KEY")):
        # Environment-to-managed-secret migration may reuse a supplied secret,
        # but only if it can still verify the target's existing browser cookies.
        managed = aws_json(runner, s, "secretsmanager", "get-secret-value",
                           "--secret-id", s["secret_arn"], "--version-stage", "AWSCURRENT")
        try:
            payload = json.loads(managed["SecretString"])
            if not isinstance(payload, dict):
                raise ValueError("Secret payload must be an object")
            for key in SECRET_KEYS:
                if isinstance(payload.get(key), str):
                    REDACTIONS.append(payload[key])
            fallbacks = payload.get("FLASK_SECRET_KEY_FALLBACKS", [])
            preserved = payload.get("FLASK_SECRET_KEY") == old["FLASK_SECRET_KEY"] or (
                isinstance(fallbacks, list) and old["FLASK_SECRET_KEY"] in fallbacks)
        except (KeyError, TypeError, ValueError):
            raise SetupError("The selected runtime secret has an invalid browser-identity payload") from None
        if not preserved:
            raise SetupError("The selected secret cannot verify existing browser identities; preserve the signing key or a fallback key")
    if not s.get("geoserver_url"):
        s["geoserver_url"] = old.get("GEOSERVER_URL", "")
    if not s.get("secret_arn") and not valid_secret(
            s.get("secrets", {}).get("TWITTERAPIIO_KEY") or old.get("TWITTERAPIIO_KEY")):
        if s.get("_interactive"):
            s.setdefault("secrets", {})["TWITTERAPIIO_KEY"] = ask("twitterapi.io key for the remote runtime", secret=True)
        else:
            raise SetupError("Provide an existing runtime secret ARN or provider key; the target has no configured key")
    return validate_settings(s)


def aws_setup(s, runner):
    if not shutil.which("aws") or not shutil.which("ssh"):
        raise SetupError("AWS setup requires AWS CLI credentials and OpenSSH: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html")
    aws_json(runner, s, "sts", "get-caller-identity")
    output = private_dir(s["output_dir"])
    # Recover non-secret parameters on a rerun, never create a new runtime secret
    # or key pair for an already existing stack.
    current = aws_json(runner, s, "cloudformation", "describe-stacks",
                       "--stack-name", s["stack_name"], check=False)
    if current:
        parameters = {p["ParameterKey"]: p.get("ParameterValue", "") for p in current["Stacks"][0].get("Parameters", [])}
        if not s.get("key_name"):
            s["key_name"] = parameters.get("KeyName", "")
        if not s.get("secret_arn"):
            s["secret_arn"] = parameters.get("RuntimeSecretArn", "")
    if not s.get("secret_arn"):
        env_path = Path(s.get("source_env_file") or ROOT / ".env")
        previous = s.get("_remote_env", {}) if s["mode"] == "aws-existing" else (
            parse_env(env_path.read_text()) if env_path.exists() else {})
        payload = secret_payload(s, previous)
        with tempfile.TemporaryDirectory(prefix="tweetmapper-secret-") as directory:
            secret_file = Path(directory) / "runtime.json"
            write_private(secret_file, json.dumps(payload, ensure_ascii=False))
            created = aws_json(runner, s, "secretsmanager", "create-secret", "--name",
                s["stack_name"] + "/runtime-" + secrets.token_hex(3),
                "--secret-string", "file://" + str(secret_file),
                *(["--kms-key-id", s["kms_key_arn"]] if s.get("kms_key_arn") else []))
            s["secret_arn"] = created["ARN"]
        save_settings(s)
    description = aws_json(runner, s, "secretsmanager", "describe-secret", "--secret-id", s["secret_arn"])
    key_id = description.get("KmsKeyId")
    if s.get("kms_key_arn") and key_id in (None, "", "alias/aws/secretsmanager"):
        raise SetupError("The runtime secret uses the AWS-managed key, not the selected customer KMS key")
    if key_id and key_id != "alias/aws/secretsmanager":
        if not key_id.startswith("arn:"):
            key_id = aws_json(runner, s, "kms", "describe-key", "--key-id", key_id)["KeyMetadata"]["Arn"]
        if s.get("kms_key_arn") and s["kms_key_arn"] != key_id:
            raise SetupError("The selected KMS key does not match the runtime secret")
        s["kms_key_arn"] = key_id
    existing_role = ""
    needs_profile = False
    if s["mode"] == "aws-existing":
        details = aws_json(runner, s, "ec2", "describe-instances", "--instance-ids", s["instance_id"])
        instance = details["Reservations"][0]["Instances"][0]
        if instance["State"]["Name"] != "running":
            raise SetupError("The existing EC2 instance must be running")
        s["ssh_host"] = s.get("ssh_host") or instance.get("PublicDnsName") or instance.get("PublicIpAddress") or instance.get("PrivateIpAddress")
        profile = instance.get("IamInstanceProfile", {}).get("Arn", "").split("/")[-1]
        needs_profile = not bool(profile)
        if profile:
            role = aws_json(runner, s, "iam", "get-instance-profile", "--instance-profile-name", profile)
            existing_role = role["InstanceProfile"]["Roles"][0]["RoleName"]
            if current and not parameters.get("ExistingRoleName"):
                prior = {item["OutputKey"]: item["OutputValue"] for item in current["Stacks"][0].get("Outputs", [])}
                if existing_role == prior.get("RuntimeRoleName"):
                    # This profile was created by this stack on the first run.
                    # Keep that condition true instead of deleting our own role.
                    existing_role = ""
    elif not s.get("key_name"):
        if current:
            raise SetupError("Supply the existing stack's EC2 key pair and private key; AWS cannot recover a lost private key")
        key_name = s["stack_name"] + "-" + secrets.token_hex(3)
        key = aws_json(runner, s, "ec2", "create-key-pair", "--key-name", key_name,
                       "--key-type", "ed25519", "--key-format", "pem")
        REDACTIONS.append(key["KeyMaterial"])
        path = output / (key_name + ".pem")
        write_private(path, key["KeyMaterial"])
        s.update(key_name=key_name, ssh_key=str(path))
        save_settings(s)
    params = {"ProvisionInstance": "true" if s["mode"] == "aws-new" else "false",
              "RuntimeSecretArn": s["secret_arn"], "KmsKeyArn": s.get("kms_key_arn", ""),
              "ExistingRoleName": existing_role, "KeyName": s.get("key_name", ""),
              "AllowedSshCidr": s.get("ssh_cidr", "127.0.0.1/32"),
              "InstanceType": s.get("instance_type", "t3.large"),
              "DataVolumeSize": str(s.get("data_volume_size", 60))}
    if current and s["mode"] == "aws-new":
        state = current["Stacks"][0]
        if state["StackStatus"] not in ("CREATE_COMPLETE", "UPDATE_COMPLETE"):
            raise SetupError("The existing stack needs CloudFormation review before setup can continue")
        if any(str(parameters.get(key, "")) != str(value) for key, value in params.items()):
            raise SetupError("Infrastructure settings differ from the existing stack. Review an explicit CloudFormation change set; ordinary setup reuses the existing host and disk.")
        print("Reusing the completed EC2 stack and retained data disk.")
    else:
        if current and s["mode"] == "aws-existing":
            tags = {item["Key"]: item["Value"] for item in current["Stacks"][0].get("Tags", [])}
            if tags.get("TweetMapperInstance") not in (None, s["instance_id"]):
                raise SetupError("This stack manages a different instance; choose a new stack name")
        runner.run(["aws", "--region", s["region"], "cloudformation", "deploy",
                    "--template-file", str(ROOT / "deploy/aws/tweetmapper.cloudformation.json"),
                    "--stack-name", s["stack_name"], "--capabilities", "CAPABILITY_NAMED_IAM",
                    "--no-fail-on-empty-changeset", "--tags", "TweetMapperInstance=" + s.get("instance_id", "new"),
                    "--parameter-overrides", *[key + "=" + value for key, value in params.items()]])
    deployed = aws_json(runner, s, "cloudformation", "describe-stacks", "--stack-name", s["stack_name"])
    outputs = {item["OutputKey"]: item["OutputValue"] for item in deployed["Stacks"][0].get("Outputs", [])}
    if s["mode"] == "aws-new":
        live = aws_json(runner, s, "ec2", "describe-instances", "--instance-ids", outputs["InstanceId"])
        instance = live["Reservations"][0]["Instances"][0]
        if instance["State"]["Name"] != "running":
            raise SetupError("Start the existing EC2 instance before reconfiguring its application")
        address = instance.get("PublicDnsName") or instance.get("PublicIpAddress")
        if not address:
            raise SetupError("The EC2 host has no reachable public SSH address")
        s.update(instance_id=outputs["InstanceId"], ssh_host=address,
                 ssh_user=s.get("ssh_user") or outputs["SSHUser"])
    elif needs_profile:
        aws_json(runner, s, "ec2", "associate-iam-instance-profile", "--instance-id", s["instance_id"],
                 "--iam-instance-profile", "Name=" + outputs["InstanceProfileName"])
    aws_json(runner, s, "ec2", "modify-instance-metadata-options", "--instance-id", s["instance_id"],
             "--http-put-response-hop-limit", "2", "--http-endpoint", "enabled", "--http-tokens", "required")
    save_settings(s)
    remote_deploy(s, runner)


def ssh_argv(s, output=None):
    host, user = s.get("ssh_host", ""), s.get("ssh_user", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
        raise SetupError("Invalid SSH host or username")
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "StrictHostKeyChecking=accept-new"]
    # Honor the operator's SSH configuration and existing host-key database.
    # accept-new adds a first connection but still rejects changed host keys.
    if s.get("ssh_key"):
        key = Path(s["ssh_key"]).expanduser().resolve()
        if not key.is_file():
            raise SetupError("SSH private key does not exist")
        argv += ["-i", str(key)]
    return argv + [user + "@" + host]


def remote_deploy(s, runner):
    output = private_dir(s["output_dir"])
    ssh = ssh_argv(s, output)
    print("Waiting for SSH and cloud initialization...")
    for attempt in range(40):
        status = runner.run(ssh + ["true"], capture=True, check=False)
        if not status.returncode:
            break
        time.sleep(5)
    else:
        raise SetupError("SSH is unavailable; check the key, SSH CIDR, routing and instance address")
    runner.run(ssh + ["if command -v cloud-init >/dev/null 2>&1; then sudo cloud-init status --wait; fi"])
    stage = "/tmp/tweetmapper-setup-" + uuid.uuid4().hex
    release = s["app_dir"].rstrip("/") + "/releases/" + str(time.time_ns())
    remote_env = "/etc/tweetmapper/.env"
    host = {key: value for key, value in s.items() if not key.startswith("_") and key not in
            ("secrets", "ssh_key", "ssh_host", "ssh_user", "source_env_file")}
    host.update(mode="aws-host", output_dir="/etc/tweetmapper/setup", env_file=remote_env,
                install_docker=s["install_docker"], require_data_mount=s.get("require_data_mount", False) or s["mode"] == "aws-new")
    if s["mode"] == "aws-new":
        host["bind_data_dir"] = "/srv/tweetmapper/data"
    runner.run(ssh + [shlex.join(["mkdir", "-m", "700", stage])])
    try:
        with tempfile.TemporaryDirectory(prefix="tweetmapper-source-") as directory:
            archive = Path(directory) / "source.tar.gz"
            build_source_archive(ROOT, archive, exclude_paths=[s.get("ssh_key"), s.get("source_env_file"), s.get("_config_path")])
            # SSH carries only source code and public AWS/gateway metadata.
            # Secret values were sent directly to Secrets Manager, never here.
            with archive.open("rb") as stream:
                result = subprocess.run(ssh + ["cat > " + shlex.quote(stage + "/source.tar.gz")],
                                        stdin=stream, stderr=subprocess.PIPE)
            if result.returncode:
                raise SetupError("Source transfer failed")
        runner.run(ssh + ["cat > " + shlex.quote(stage + "/settings.json")],
                   input_data=json.dumps(host))
        if s.get("_remote_env_text"):
            runner.run(ssh + ["umask 077; cat > " + shlex.quote(stage + "/source.env")],
                       input_data=s["_remote_env_text"], capture=True)
            host["source_env_file"] = stage + "/source.env"
            runner.run(ssh + ["cat > " + shlex.quote(stage + "/settings.json")], input_data=json.dumps(host))
        # Extract only the trusted setup entry first, then it validates every
        # archive member before installing a release into the stable app path.
        extract = ("import tarfile,sys,pathlib;t=tarfile.open(sys.argv[1]);"
                   "m=t.getmember('setup.py');assert m.isfile();"
                   "pathlib.Path(sys.argv[2]).write_bytes(t.extractfile(m).read())")
        runner.run(ssh + [shlex.join(["python3", "-c", extract,
                    stage + "/source.tar.gz", stage + "/setup.py"])])
        runner.run(ssh + [shlex.join(["sudo", "python3", stage + "/setup.py", "--extract-source",
                    stage + "/source.tar.gz", "--destination", release, "--no-banner"])])
        runner.run(ssh + [shlex.join(["sudo", "python3", release + "/setup.py", "--config",
                    stage + "/settings.json", "--mode", "aws-host", "--yes", "--no-banner"])])
        runner.run(ssh + [shlex.join(["sudo", "ln", "-sfn", release, s["app_dir"].rstrip("/") + "/current"])])
        print("AWS deployment ready: " + s["instance_id"])
        if s["access"] == "tunnel":
            print("Open a tunnel in another terminal:")
            print(shlex.join(ssh[:-1] + ["-N", "-L", f"{s['port']}:127.0.0.1:{s['port']}", ssh[-1]]))
        print("Open " + app_url(s))
    finally:
        runner.run(ssh + [shlex.join(["rm", "-rf", "--", stage])], check=False, capture=True)


def summarize(s):
    print("\nSetup plan")
    for key in ("mode", "project_name", "volume_name", "port", "access", "domain", "base_path",
                "identity_mode", "identity_header", "region", "stack_name", "instance_id", "instance_type",
                "ssh_cidr", "ssh_host", "ssh_user", "ssh_key", "key_name", "data_volume_size", "app_dir",
                "secrets_provider", "secret_arn", "bind_data_dir"):
        if s.get(key) not in ("", None):
            print(f"  {key}: {s[key]}")
    if s["mode"] in ("aws-new", "aws-existing"):
        print("  AWS will create/update the displayed CloudFormation resources and runtime secret access.")
        print("  New EC2/EBS resources incur AWS charges. Existing IAM role permissions may gain secret access.")
        print("  EC2 metadata: IMDSv2 required, endpoint enabled, container hop limit 2.")
    print("  Secret values are hidden. Existing data volumes are retained.")


def hydrate_settings(s):
    """Use host metadata only for a deployment on this host."""
    if s.get("mode", "local") not in ("local", "aws-host"):
        return s
    initial_env = Path(s.get("env_file") or (ROOT / ".env" if s.get("mode", "local") == "local" else "/etc/tweetmapper/.env"))
    old = parse_env(initial_env.read_text()) if initial_env.exists() else {}
    for key, variable in (("identity_mode", "TWEETMAPPER_IDENTITY_MODE"),
                          ("identity_header", "TWEETMAPPER_IDENTITY_HEADER"),
                          ("admin_actors", "TWEETMAPPER_ADMIN_ACTORS"),
                          ("secrets_provider", "TWEETMAPPER_SECRETS_PROVIDER"),
                          ("secret_arn", "TWEETMAPPER_AWS_SECRET_ID"), ("region", "AWS_REGION")):
        if old.get(variable):
            s.setdefault(key, old[variable])
    return s


def main(argv=None):
    if sys.version_info < (3, 9):
        raise SetupError("TweetMapper setup requires Python 3.9 or newer")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--config", type=Path, help="JSON configuration; keep secret-bearing input private")
    parser.add_argument("--output-dir", type=Path, help="Generated configuration directory")
    parser.add_argument("--configure-only", action="store_true", help="Write host configuration without Docker changes")
    parser.add_argument("--dry-run", action="store_true", help="Show a plan; no files, commands or cloud changes")
    parser.add_argument("--yes", action="store_true", help="Apply a complete JSON configuration without prompts")
    parser.add_argument("--action", choices=("setup", "start", "stop", "status", "logs"), default="setup")
    parser.add_argument("--banner", action="store_true", help="Display the terminal logo and exit")
    parser.add_argument("--no-banner", action="store_true")
    parser.add_argument("--extract-source", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--destination", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not args.no_banner:
        banner()
    if args.banner:
        return 0
    if os.name == "nt" and not args.dry_run:
        raise SetupError("Run setup in a WSL2 Linux terminal with Docker Desktop integration; native Windows installation is not supported")
    if args.extract_source:
        if not args.destination:
            raise SetupError("An extraction destination is required")
        safe_extract(args.extract_source, args.destination)
        return 0
    output = (args.output_dir or ROOT / ".tweetmapper").expanduser().absolute()
    config = args.config or output / "settings.json"
    s = json.loads(config.read_text()) if config.exists() else {}
    if not isinstance(s, dict):
        raise SetupError("Setup configuration must be a JSON object")
    if set(s) - SETTINGS_KEYS:
        raise SetupError("Unknown setup configuration fields; use the documented metadata keys and secrets object")
    s["_provided_fields"] = tuple(s)
    s["_config_path"] = str(config.resolve())
    if s.get("secrets") and config.resolve().is_relative_to(ROOT):
        relative = config.resolve().relative_to(ROOT)
        if not any(part in (".tweetmapper", "secrets") for part in relative.parts):
            raise SetupError("Keep secret-bearing setup JSON outside the checkout or inside .tweetmapper/secrets")
    s["output_dir"] = str(output if args.output_dir or not s.get("output_dir") else Path(s["output_dir"]).expanduser().absolute())
    if args.mode and s.get("mode") != args.mode:
        if not args.config:
            s = {"output_dir": s["output_dir"]}
        s["mode"] = args.mode
        if args.mode in ("aws-new", "aws-existing"):
            s["secrets_provider"] = "aws_secrets_manager"
    s["_interactive"] = not args.yes
    s["_mode_explicit"] = bool(args.mode)
    if s.get("mode"):
        s = hydrate_settings(s)
    runner = Runner()
    if args.action == "setup" and not args.yes and not args.dry_run:
        s = collect_settings(s, runner)
    s.setdefault("mode", "local")
    s.setdefault("env_file", str(ROOT / ".env") if s["mode"] == "local" else "/etc/tweetmapper/.env")
    s = validate_settings(s)
    if args.dry_run:
        summarize(s)
        print("Dry run: nothing was written or started.")
        return 0
    if args.action != "setup":
        if s["mode"] in ("aws-new", "aws-existing"):
            remote = s.get("app_dir", "/opt/tweetmapper") + "/current/setup.py"
            command = ["sudo", "python3", remote, "--config", "/etc/tweetmapper/setup/settings.json",
                       "--action", args.action, "--yes", "--no-banner"]
            runner.run(ssh_argv(s, s["output_dir"]) + [shlex.join(command)])
        else:
            if not s.get("compose_file"):
                raise SetupError("Run setup first, or select its settings.json with --config")
            command = {"start": ["up", "-d", "--wait", "--wait-timeout", "600"],
                       "stop": ["stop"], "status": ["ps"], "logs": ["logs", "--tail", "100", "-f"]}[args.action]
            if args.action == "start":
                available = runner.run(["docker", "image", "inspect",
                                        s["project_name"] + "-tweetmapper-backend:setup"], capture=True, check=False)
                if available.returncode:
                    runner.run(compose_argv(s) + ["build"])
                with maintenance_hold(runner, s):
                    runner.run(compose_argv(s) + command)
                return 0
            if args.action == "stop":
                with volume_operation_lock(runner, s, operation="setup-stop"):
                    running = runner.run(["docker", "ps", "-q", "--filter",
                        "label=com.docker.compose.project=" + s["project_name"], "--filter",
                        "label=com.docker.compose.service=tweetmapper-backend"], capture=True)
                    if running.stdout.split():
                        # The shared storage lock is already held. Fence new
                        # execution before the final idle check and stop; the
                        # owned hold can be released offline afterward.
                        with _execution_maintenance_hold(runner, s):
                            ensure_idle(runner, s)
                            runner.run(compose_argv(s) + command)
                    else:
                        ensure_idle(runner, s)
                        runner.run(compose_argv(s) + command)
                return 0
            runner.run(compose_argv(s) + command)
        return 0
    if s["mode"] == "aws-existing":
        s = prepare_existing_aws(s, runner)
    summarize(s)
    if not args.yes and not yes("Apply this setup plan"):
        print("Cancelled. No configuration or services changed.")
        return 0
    if s["mode"] in ("aws-new", "aws-existing"):
        if args.configure_only:
            raise SetupError("Use --dry-run for AWS plans; --configure-only writes local/EC2-host configuration")
        aws_setup(s, runner)
    else:
        configure_host(s, runner, args.configure_only)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (SetupError, ValueError, OSError) as error:
        print("Setup stopped: " + redact(error), file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print("\nSetup cancelled.", file=sys.stderr)
        sys.exit(130)

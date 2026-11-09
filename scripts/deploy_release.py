"""Deploy pulled release images to an existing manual Compose installation.

No source build, new installation, credential rewrite or automatic rollback is
performed. Backup/restore/setup share the same per-volume operation lock.
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tweetmapper_release_setup", ROOT / "setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)

SERVICES = ("tweetmapper-backend", "tweetmapper-frontend")
IMPORTANT_ENV = setup.SECRET_KEYS | {
    "TWEETMAPPER_SECRETS_PROVIDER", "TWEETMAPPER_AWS_SECRET_ID", "AWS_REGION",
    "AWS_DEFAULT_REGION", "TWEETMAPPER_IDENTITY_MODE", "TWEETMAPPER_IDENTITY_HEADER",
    "TWEETMAPPER_ADMIN_ACTORS", "TRUSTED_PROXY_COUNT", "CORS_ORIGINS", "GEOSERVER_URL",
    "QUEUE_DISPATCH_ENABLED", "AUTOMATION_SCHEDULER_ENABLED",
    "TWEETMAPPER_PROJECTS_DIR", "TWEETMAPPER_ARCHIVE_DIR", "UPLOAD_FOLDER", "TWEETMAPPER_CONTROL_DB",
}
HEALTH_CHECK = (
    "import json,urllib.request;"
    "print(json.dumps(json.load(urllib.request.urlopen('http://127.0.0.1:5000/health',timeout=10))))"
)


def require(value, message):
    if not value:
        raise setup.SetupError(message)


def image_repository(reference):
    require(isinstance(reference, str) and "/" in reference and re.fullmatch(r"[a-z0-9][a-z0-9./_-]*(?::[A-Za-z0-9_.-]+|@sha256:[a-f0-9]{64})", reference),
            "Use a fully qualified, tagged release image or sha256 digest")
    return reference.split("@", 1)[0].rsplit(":", 1)[0] if "@" not in reference else reference.split("@", 1)[0]


def environment(container):
    return dict(value.split("=", 1) for value in container["Config"].get("Env", []) if "=" in value)


def routing_labels(labels):
    return {key: value for key, value in (labels or {}).items() if key.startswith("traefik.")}


def data_mount(container):
    mounts = [mount for mount in container.get("Mounts", []) if mount.get("Destination") == "/data"]
    require(len(mounts) == 1 and mounts[0].get("Type") == "volume", "Existing /data must be its named Docker volume")
    return mounts[0]["Name"]


def deploy(compose_file, env_file, backend_image, frontend_image, *, runner=None, receipt=None):
    runner = runner or setup.Runner()
    compose_file, env_file = Path(compose_file).resolve(), Path(env_file).resolve()
    require(compose_file.is_file() and env_file.is_file(), "Existing Compose and runtime environment files are required")
    private_env = setup.parse_env(env_file.read_text())
    setup.REDACTIONS.extend(value for key, value in private_env.items() if key in setup.SECRET_KEYS and value)
    requested = dict(zip(SERVICES, (backend_image, frontend_image)))
    repositories = {service: image_repository(image) for service, image in requested.items()}
    process_env = dict(os.environ, ENV_FILE=str(env_file), BACKEND_IMAGE=backend_image, FRONTEND_IMAGE=frontend_image)
    command = ["docker", "compose", "--env-file", str(env_file), "-f", str(compose_file)]

    def compose(*args, capture=True):
        return runner.run(command + list(args), capture=capture, env=process_env)

    def document():
        return json.loads(compose("config", "--format", "json").stdout)

    def inspect(service):
        identifiers = compose("ps", "-a", "-q", service).stdout.split()
        require(len(identifiers) == 1, "Release deployment requires one existing " + service + "; use setup.py for installation")
        return json.loads(runner.run(["docker", "inspect", identifiers[0]], capture=True).stdout)[0]

    proposed = document()
    project = proposed.get("name")
    require(project and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project), "Compose project name could not be verified")
    services = proposed.get("services") or {}
    require(all(service in services and services[service].get("image") == requested[service] for service in SERVICES),
            "Compose must use the supplied BACKEND_IMAGE and FRONTEND_IMAGE release references")
    before = {service: inspect(service) for service in SERVICES}
    for service in SERVICES:
        require(not services[service].get("ports") and not (before[service].get("HostConfig") or {}).get("PortBindings"),
                "The manual gateway release profile must not publish host ports; retain authenticated Traefik routing")
        require(before[service]["Config"]["Labels"].get("com.docker.compose.project") == project,
                "Existing container belongs to a different Compose project")
        require(routing_labels(before[service]["Config"].get("Labels")) == routing_labels(services[service].get("labels")),
                "Gateway routing/authentication differs; align the existing middleware chains before image-only deployment")
    volume = data_mount(before[SERVICES[0]])
    mounts = [mount for mount in services[SERVICES[0]].get("volumes", []) if mount.get("target") == "/data"]
    require(len(mounts) == 1 and mounts[0].get("type") == "volume", "Proposed /data is not a named volume")
    volume_config = (proposed.get("volumes") or {}).get(mounts[0]["source"]) or {}
    require(volume_config.get("name") == volume, "Proposed data volume differs from the running installation")
    actual_volume = json.loads(runner.run(["docker", "volume", "inspect", volume], capture=True).stdout)[0]
    require((actual_volume.get("Options") or {}) == (volume_config.get("driver_opts") or {}),
            "Existing data-volume mount options differ from Compose")
    require((actual_volume.get("Labels") or {}).get("com.docker.compose.project", project) == project,
            "The data volume belongs to another Compose project")
    before_env = environment(before[SERVICES[0]])
    setup.ensure_maintenance_layout(before_env)
    proposed_env = services[SERVICES[0]].get("environment") or {}
    require(all(before_env.get(key, "") == str(proposed_env.get(key) or "") for key in IMPORTANT_ENV),
            "Signing, provider or identity settings differ; use the setup/configuration workflow before image-only deployment")

    # Long downloads occur before execution is held. Pull only these services;
    # other applications sharing a host must not be changed by this command.
    compose("pull", *SERVICES, capture=False)
    pinned = {}
    for service in SERVICES:
        info = json.loads(runner.run(["docker", "image", "inspect", requested[service]], capture=True).stdout)[0]
        candidates = [digest for digest in info.get("RepoDigests", [])
                      if digest.startswith(repositories[service] + "@sha256:")
                      and re.fullmatch(r".+@sha256:[a-f0-9]{64}", digest)]
        if "@" in requested[service]:
            require(requested[service] in candidates, "Pulled content does not match the requested digest")
            pinned[service] = requested[service]
        else:
            descriptor = repositories[service] + "@" + (info.get("Descriptor") or {}).get("digest", "")
            if descriptor in candidates:
                pinned[service] = descriptor
            else:
                require(len(set(candidates)) == 1, "The pulled release image has no unambiguous matching repository digest; supply its exact sha256 reference")
                pinned[service] = candidates[0]
    process_env.update(BACKEND_IMAGE=pinned[SERVICES[0]], FRONTEND_IMAGE=pinned[SERVICES[1]])
    pinned_document = copy.deepcopy(proposed)
    for service in SERVICES:
        pinned_document["services"][service]["image"] = pinned[service]
    require(document() == pinned_document, "Compose/runtime configuration changed while pulling images")
    settings = {"project_name": project, "volume_name": volume, "env_file": str(env_file),
                "_proposed_env": proposed_env, "_maintenance_image": pinned[SERVICES[0]]}
    token = uuid.uuid4().hex
    setup.REDACTIONS.append(token)
    state = {"stage": "preflight", "project": project, "volume": volume, "images": pinned,
             "owned_hold": False, "hold_released": False}

    def save():
        if receipt is not None:
            path = Path(receipt)
            setup.private_dir(path.parent)
            setup.write_private(path, json.dumps(state, indent=2) + "\n")

    def gate(action):
        response = setup.volume_command(runner, settings, action, token)
        return json.loads(response.stdout) if response.stdout.strip() else None

    def hold_status():
        code = ("import json,sys;from pathlib import Path;p=Path('/data/projects/.execution-paused.json');"
                "x=json.loads(p.read_text()) if p.exists() else {};"
                "print(json.dumps({'paused':p.exists(),'ours':x.get('setup_token')==sys.argv[1]}))")
        response = compose("exec", "-T", SERVICES[0], "python", "-c", code, token)
        return json.loads(response.stdout)

    save()
    with setup.volume_operation_lock(runner, settings, operation="release"):
        setup.ensure_idle(runner, settings)
        gate("check")
        require(not hold_status()["paused"], "An existing execution hold was preserved; reconcile it before deployment")
        acquired = gate("acquire")
        require(acquired and acquired.get("owned") is True, "An existing execution hold was preserved; reconcile it before deployment")
        state.update(stage="held", owned_hold=True)
        try:
            save()
            setup.ensure_idle(runner, settings)
            gate("check")
            require(document() == pinned_document, "Compose/runtime configuration changed during maintenance admission")
            for service in SERVICES:
                current = inspect(service)
                require(current["Id"] == before[service]["Id"], "The running deployment changed concurrently")
            compose("up", "-d", "--no-deps", "--no-build", "--wait", "--wait-timeout", "180", SERVICES[0], capture=False)
            state["stage"] = "backend-updated"
            save()
            # Private in-container health is authoritative even when the public
            # gateway deliberately rejects unauthenticated HTTP requests.
            for attempt in range(30):
                status = compose("exec", "-T", SERVICES[0], "python", "-c", HEALTH_CHECK)
                if json.loads(status.stdout).get("status") == "ok":
                    break
                if attempt < 29:
                    time.sleep(2)
            else:
                raise setup.SetupError("Deploy health check failed: status never reached ok")
            compose("up", "-d", "--no-deps", "--no-build", "--wait", "--wait-timeout", "180", SERVICES[1], capture=False)
            for service in SERVICES:
                current = inspect(service)
                require(current["Config"].get("Image") == pinned[service], "Running service does not match the pinned release")
                require(routing_labels(current["Config"].get("Labels")) == routing_labels(before[service]["Config"].get("Labels")),
                        "Existing gateway routing/authentication changed")
            current = inspect(SERVICES[0])
            require(data_mount(current) == volume, "Data mount changed during deployment")
            after_env = environment(current)
            require(all(before_env.get(key, "") == after_env.get(key, "") for key in IMPORTANT_ENV),
                    "Runtime signing, provider or identity settings changed")
            setup.ensure_idle(runner, settings)
            gate("check")
            require(hold_status()["ours"], "Maintenance hold ownership changed; preserving the current hold for review")
            gate("release")
            require(not hold_status()["paused"], "Another execution hold remains; preserving it for review")
            state.update(stage="ready", owned_hold=False, hold_released=True)
            save()
        except Exception:
            # A failed update must not silently resume queues or remove another
            # operator's hold. Reconciliation/resume is an explicit operation.
            state["stage"] = "failed-held"
            save()
            raise
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-file", type=Path, default=ROOT / "docker/docker-compose.ec2.yml")
    parser.add_argument("--env-file", type=Path, default=Path("/etc/tweetmapper/.env"))
    parser.add_argument("--backend-image", required=True)
    parser.add_argument("--frontend-image", required=True)
    parser.add_argument("--receipt", type=Path, default=ROOT / ".tweetmapper/release.json")
    args = parser.parse_args(argv)
    try:
        result = deploy(args.compose_file, args.env_file, args.backend_image, args.frontend_image, receipt=args.receipt)
        print(json.dumps(result, indent=2))
        return 0
    except (setup.SetupError, OSError, ValueError, KeyError) as error:
        print("Release stopped: " + setup.redact(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

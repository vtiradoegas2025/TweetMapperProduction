"""Release admission and failure behavior with a stateful, offline Docker CLI."""
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_under_test", ROOT / "scripts/deploy_release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

BACK = "ghcr.io/example/tweetmapper-backend:v1.0.0"
FRONT = "ghcr.io/example/tweetmapper-frontend:v1.0.0"
DIGESTS = {BACK: BACK.rsplit(":", 1)[0] + "@sha256:" + "a" * 64,
           FRONT: FRONT.rsplit(":", 1)[0] + "@sha256:" + "b" * 64}


class Docker:
    def __init__(self):
        self.calls, self.events = [], []
        self.lock, self.hold, self.busy = None, None, False
        self.health, self.race, self.bad_image = "ok", False, False
        self.aliases, self.foreign_after_up = False, False
        self.env = {"FLASK_SECRET_KEY": "synthetic-session-key", "TWITTERAPIIO_KEY": "synthetic-provider"}
        self.doc = {"name": "production", "services": {},
                    "volumes": {"tweetmapper-data": {"name": "production-data"}}}
        self.containers = {}
        for index, service in enumerate(release.SERVICES):
            labels = {"traefik.http.routers." + service + ".middlewares": "auth@file,strip"}
            self.doc["services"][service] = {"image": [BACK, FRONT][index], "labels": labels.copy()}
            self.containers[service] = {"Id": service + "-old", "Config": {
                "Image": "previous-image", "Env": [key + "=" + value for key, value in self.env.items()],
                "Labels": {**labels, "com.docker.compose.project": "production"}},
                "Mounts": [{"Destination": "/data", "Type": "volume", "Name": "production-data"}]}
        self.doc["services"][release.SERVICES[0]].update(environment=self.env.copy(),
            volumes=[{"target": "/data", "type": "volume", "source": "tweetmapper-data"}])

    def run(self, argv, *, capture=False, check=True, input_data=None, env=None):
        args = list(map(str, argv));self.calls.append(args)
        output, code = "", 0
        if args[:2] == ["docker", "compose"]:
            if "config" in args:
                doc = copy.deepcopy(self.doc)
                doc["services"][release.SERVICES[0]]["image"] = env["BACKEND_IMAGE"]
                doc["services"][release.SERVICES[1]]["image"] = env["FRONTEND_IMAGE"]
                output = json.dumps(doc)
            elif "ps" in args:
                output = self.containers[args[-1]]["Id"]
            elif "pull" in args:
                self.events.append("pull")
            elif "up" in args:
                assert self.lock and self.hold, "Replacement must be fenced by both locks"
                assert "--no-build" in args and "--no-deps" in args and "--wait" in args
                service = args[-1];self.events.append("up:" + service)
                self.containers[service]["Id"] = service + "-new"
                image = env["BACKEND_IMAGE" if service == release.SERVICES[0] else "FRONTEND_IMAGE"]
                self.containers[service]["Config"]["Image"] = "wrong-image" if self.bad_image else image
                if self.foreign_after_up:
                    self.hold = "another-operator"
            elif "exec" in args:
                if release.HEALTH_CHECK in args:
                    output = json.dumps({"status": self.health})
                else:
                    output = json.dumps({"paused": self.hold is not None, "ours": self.hold == args[-1]})
            else:
                raise AssertionError(args)
        elif args[:2] == ["docker", "inspect"]:
            output = json.dumps([next(item for item in self.containers.values() if item["Id"] == args[-1])])
        elif args[:3] == ["docker", "volume", "inspect"]:
            output = json.dumps([{"Options": {}, "Labels": {"com.docker.compose.project": "production"}}])
        elif args[:3] == ["docker", "image", "inspect"]:
            reference = args[-1]
            digest = DIGESTS.get(reference, reference)
            aliases = ["ghcr.io/another/repository@sha256:" + "c" * 64] if self.aliases else []
            output = json.dumps([{"RepoDigests": aliases + [digest], "Descriptor": {"digest": digest.split("@")[1]}}])
        elif args[:2] == ["docker", "create"]:
            if self.lock:
                code = 1
            else:
                self.lock = "c" * 64;output = self.lock;self.events.append("lock")
                assert "--network" in args and "--read-only" in args and "--cap-drop" in args
                assert not any(item in args for item in ("-v", "--mount"))
        elif args[:2] == ["docker", "rm"]:
            assert args[-1] == self.lock
            self.lock = None;self.events.append("unlock")
        elif args[:2] == ["docker", "ps"]:
            output = self.containers[release.SERVICES[0]]["Id"]
        elif args[:2] == ["docker", "exec"]:
            if self.busy:
                raise release.setup.SetupError("Reconcile unfinished collection jobs before setup")
            self.events.append("idle")
        elif args[:2] == ["docker", "run"]:
            action, token = args[-2:]
            if action == "acquire":
                if self.hold:
                    output = json.dumps({"owned": False})
                else:
                    self.hold = token;output = json.dumps({"owned": True});self.events.append("hold")
                    if self.race:self.busy = True
            elif action == "release":
                assert self.hold == token
                self.hold = None;self.events.append("release")
            elif action != "check":
                raise AssertionError(args)
            elif self.busy:
                raise release.setup.SetupError("Queue is active")
        else:
            raise AssertionError(args)
        if check and code:
            raise release.setup.SetupError("Another storage operation holds the volume lock")
        return SimpleNamespace(stdout=output, stderr="", returncode=code)


@pytest.fixture
def deployer(tmp_path, monkeypatch):
    compose, env, receipt = tmp_path / "compose.yml", tmp_path / "runtime.env", tmp_path / ".tweetmapper/release.json"
    compose.touch();env.write_text("FLASK_SECRET_KEY=synthetic-session-key\n")
    monkeypatch.setattr(release.time, "sleep", lambda *_: None)
    docker = Docker()
    def run(**kwargs):
        return release.deploy(compose, env, kwargs.pop("backend_image", BACK), kwargs.pop("frontend_image", FRONT),
                              runner=docker, receipt=receipt, **kwargs)
    return docker, run, receipt


def test_success_pins_matching_repositories_and_fences_both_replacements(deployer):
    docker, run, receipt = deployer;docker.aliases = True
    result = run()
    assert result["stage"] == "ready" and result["images"] == dict(zip(release.SERVICES, DIGESTS.values()))
    assert docker.events.index("hold") < docker.events.index("up:" + release.SERVICES[0])
    assert docker.events.index("up:" + release.SERVICES[0]) < docker.events.index("up:" + release.SERVICES[1])
    assert docker.events[-2:] == ["release", "unlock"] and docker.hold is None
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert "synthetic-session-key" not in receipt.read_text()


@pytest.mark.parametrize("condition", ["busy", "lock", "hold"])
def test_busy_work_backup_or_existing_hold_prevents_all_replacements(deployer, condition):
    docker, run, _ = deployer
    setattr(docker, condition, True if condition == "busy" else "other-operator")
    with pytest.raises(release.setup.SetupError):run()
    assert not any(event.startswith("up:") for event in docker.events)
    if condition == "lock":assert docker.lock == "other-operator" and "unlock" not in docker.events
    if condition == "hold":assert docker.hold == "other-operator"


def test_work_arriving_during_hold_admission_stops_without_replacement(deployer):
    docker, run, receipt = deployer;docker.race = True
    with pytest.raises(release.setup.SetupError):run()
    assert not any(event.startswith("up:") for event in docker.events)
    assert docker.hold and docker.lock is None and json.loads(receipt.read_text())["stage"] == "failed-held"


@pytest.mark.parametrize("change", ["volume", "signer", "gateway"])
def test_image_only_release_rejects_changed_volume_signer_and_gateway(deployer, change):
    docker, run, _ = deployer
    if change == "volume":docker.doc["volumes"]["tweetmapper-data"]["name"] = "empty-new-volume"
    if change == "signer":docker.doc["services"][release.SERVICES[0]]["environment"]["FLASK_SECRET_KEY"] = "different-key"
    if change == "gateway":docker.doc["services"][release.SERVICES[1]]["labels"] = {}
    with pytest.raises(release.setup.SetupError):run()
    assert not any(event.startswith("up:") for event in docker.events)


def test_degraded_health_keeps_own_hold_and_never_replaces_frontend(deployer):
    docker, run, receipt = deployer;docker.health = "degraded"
    with pytest.raises(release.setup.SetupError, match="never reached ok"):run()
    assert docker.events.count("up:" + release.SERVICES[0]) == 1
    assert "up:" + release.SERVICES[1] not in docker.events and "release" not in docker.events
    assert docker.hold and docker.lock is None and json.loads(receipt.read_text())["owned_hold"] is True


@pytest.mark.parametrize("failure", ["bad_image", "foreign_after_up"])
def test_content_or_hold_ownership_failure_preserves_execution_pause(deployer, failure):
    docker, run, _ = deployer;setattr(docker, failure, True)
    with pytest.raises(release.setup.SetupError):run()
    assert docker.hold and "release" not in docker.events and docker.lock is None


def test_explicit_digest_is_accepted_and_shell_text_never_reaches_docker(deployer):
    docker, run, _ = deployer
    run(backend_image=DIGESTS[BACK], frontend_image=DIGESTS[FRONT])
    docker.calls.clear()
    with pytest.raises(release.setup.SetupError):run(backend_image="ghcr.io/example/backend:v1; touch injected")
    assert docker.calls == []


@pytest.mark.parametrize("service", release.SERVICES)
@pytest.mark.parametrize("existing", [False, True])
def test_gateway_profile_cannot_publish_host_ports_during_image_deployment(deployer, service, existing):
    docker, run, _ = deployer
    if existing:
        docker.containers[service]["HostConfig"] = {"PortBindings": {"5000/tcp": [{"HostPort": "5001"}]}}
    else:
        docker.doc["services"][service]["ports"] = [{"target": 5000, "published": "5001"}]
    with pytest.raises(release.setup.SetupError, match="must not publish host ports"):run()
    assert not any(event.startswith("up:") for event in docker.events)


@pytest.mark.parametrize("key", ["TWEETMAPPER_PROJECTS_DIR", "TWEETMAPPER_ARCHIVE_DIR", "UPLOAD_FOLDER", "TWEETMAPPER_CONTROL_DB"])
def test_image_release_cannot_silently_select_a_different_evidence_or_identity_store(deployer, key):
    docker, run, _ = deployer
    docker.containers[release.SERVICES[0]]["Config"]["Env"].append(key + "=/data/retained")
    docker.doc["services"][release.SERVICES[0]]["environment"][key] = "/tmp/empty"
    with pytest.raises(release.setup.SetupError):run()
    assert not any(event.startswith("up:") for event in docker.events)


@pytest.mark.parametrize("key", ["TWEETMAPPER_PROJECTS_DIR", "TWEETMAPPER_ARCHIVE_DIR", "UPLOAD_FOLDER", "TWEETMAPPER_CONTROL_DB"])
def test_custom_stores_cannot_bypass_canonical_idle_and_backup_checks(deployer, key):
    docker, run, _ = deployer
    docker.containers[release.SERVICES[0]]["Config"]["Env"].append(key + "=/data/custom-store")
    docker.doc["services"][release.SERVICES[0]]["environment"][key] = "/data/custom-store"
    with pytest.raises(release.setup.SetupError, match="Nonstandard evidence/control-store"):run()
    assert not any(event.startswith("up:") for event in docker.events)

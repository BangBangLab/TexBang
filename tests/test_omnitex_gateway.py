"""Run gateway activation against private directories and stand-ins for system/network commands."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "enable-tex"


@pytest.fixture(scope="module", autouse=True)
def require_gateway_tools():
    required = ("bash", "flock", "realpath", "stat", "install", "mktemp", "ln", "unlink", "cmp", "readlink")
    if sys.platform != "linux" or any(shutil.which(tool) is None for tool in required):
        pytest.skip("The optional Nginx activation tool requires Bash and Linux utilities.")
    if b"GNU coreutils" not in subprocess.run(["stat", "--version"], capture_output=True).stdout:
        pytest.skip("The gateway activation tool uses GNU coreutils options.")


def executable(path, text):
    path.write_text("#!/usr/bin/env bash\nset -eu\n" + text)
    path.chmod(0o755)


@pytest.fixture
def gateway(tmp_path):
    bins = tmp_path / "bin"
    stored = tmp_path / "stored sites"
    enabled = tmp_path / "enabled sites"
    for directory in (bins, stored, enabled):
        directory.mkdir()
    config = tmp_path / "paper.conf"
    config.write_text("# synthetic site\n")
    log = tmp_path / "calls"
    log.touch()
    executable(bins / "sudo", """
echo "sudo $1 ${2-}" >> "$CALLS"
if [[ ${BREAK_CMD:-} == "$1" ]]; then
    case ${DURING_FAILURE:-} in
        edit-site) printf '# kept change' > "$TEST_SITE" ;;
        replace-site) cp -- "$TEST_SITE" "$TEST_SITE.tmp"; mv -Tf -- "$TEST_SITE.tmp" "$TEST_SITE" ;;
        replace-link) ln -s -- "$TEST_SITE" "$TEST_LINK.tmp"; mv -Tf -- "$TEST_LINK.tmp" "$TEST_LINK" ;;
    esac
    echo 'synthetic command failure' >&2
    exit 57
fi
case $1 in
    nginx) test "$2" = -t ;;
    systemctl) test "$2 $3" = 'reload nginx' ;;
    ln|unlink) exec "$@" ;;
    *) exit 75 ;;
esac
""")
    executable(bins / "sleep", ":")
    executable(bins / "curl", """
out=
while [[ $1 != -- ]]; do
    case $1 in -o) out=$2; shift 2 ;; *) shift ;; esac
done
url=$2
echo "http $url" >> "$CALLS"
case $url in
    "$TEST_ORIGIN"/|https://*.example.invalid:18443/)
        printf '<title>NextTex</title>' > "$out"; printf 401 ;;
    http://*.example.invalid:18080/)
        name=${url#http://}; name=${name%:18080/}
        printf '308 https://%s:18443/' "$name" ;;
    https://*.example.invalid:18443/api/instance)
        printf '{"error":"unauthorized"}' > "$out"; printf 401 ;;
    *) exit 79 ;;
esac
""")
    origin = "http://127.0.0.1:18450"
    args = ["--config", str(config), "--gateway-dir", str(stored), "--enabled-dir", str(enabled),
            "--origin", origin, "--host", "paper.example.invalid", "--host", "alt.example.invalid",
            "--http-port", "18080", "--https-port", "18443"]
    env = {**os.environ, "PATH": f"{bins}:{os.environ['PATH']}", "TMPDIR": str(tmp_path),
           "CALLS": str(log), "TEST_ORIGIN": origin, "TEST_SITE": str(stored / config.name),
           "TEST_LINK": str(enabled / config.name)}

    def run(*flags, break_cmd="", during=""):
        return subprocess.run([str(SCRIPT), *flags], cwd=tmp_path, env={**env, "BREAK_CMD": break_cmd, "DURING_FAILURE": during},
                              text=True, capture_output=True)

    return run, args, config, stored / config.name, enabled / config.name, log


def test_check_has_no_side_effects(gateway):
    run, args, config, site, link, calls = gateway
    assert run().returncode != 0
    assert run("--help").returncode == 0
    assert run("--apply", "--config", str(config)).returncode != 0
    assert run("--check", *args).returncode == 0
    for invalid in (["--origin", "http://name:password@paper.example.invalid/"],
                    ["--host", "../invalid"], ["--http-port", "65536"]):
        assert run("--apply", *args, *invalid).returncode != 0
    assert not calls.read_text() and not site.exists() and not link.is_symlink()


def test_explicit_activation_and_idempotent_recheck(gateway):
    run, args, config, site, link, calls = gateway
    for _ in range(2):
        result = run("--apply", *args)
        assert result.returncode == 0, result.stderr
        assert site.read_bytes() == config.read_bytes()
        assert link.is_symlink() and link.resolve() == site
    output = calls.read_text()
    assert output.count("sudo ln ") == 1
    assert output.count("sudo nginx -t") == output.count("sudo systemctl reload") == 2
    for name in ("paper", "alt"):
        assert output.count(f"http://{name}.example.invalid:18080/") == 2
        assert output.count(f"https://{name}.example.invalid:18443/api/instance") == 2


def test_conflicts_remain_untouched(gateway):
    run, args, config, site, link, calls = gateway
    site.write_text("# unrelated site")
    assert run("--apply", *args).returncode != 0
    assert site.read_text() == "# unrelated site" and not calls.read_text()
    site.unlink()
    link.symlink_to(link.parent / "missing.conf")
    assert run("--apply", *args).returncode != 0
    assert link.is_symlink() and not calls.read_text()


@pytest.mark.parametrize("failure", ["ln", "nginx", "systemctl"])
def test_failed_first_activation_can_be_fixed_and_retried(gateway, failure):
    run, args, config, site, link, _ = gateway
    failed = run("--apply", *args, break_cmd=failure)
    assert failed.returncode == 57 and "synthetic command failure" in failed.stderr
    assert not link.is_symlink() and not site.exists()
    config.write_text("# corrected\n")
    assert run("--apply", *args).returncode == 0
    assert link.resolve() == site and site.read_bytes() == config.read_bytes()


def test_existing_site_and_link_survive_reload_failure(gateway):
    run, args, config, site, link, _ = gateway
    site.write_bytes(config.read_bytes())
    assert run("--apply", *args, break_cmd="nginx").returncode == 57
    assert not link.is_symlink() and site.read_bytes() == config.read_bytes()
    link.symlink_to(site)
    assert run("--apply", *args, break_cmd="systemctl").returncode == 57
    assert link.is_symlink() and link.resolve() == site and site.read_bytes() == config.read_bytes()
    config.write_text("# correction awaiting admin review\n")
    assert run("--check", *args).returncode != 0 and config.read_bytes() != site.read_bytes()


@pytest.mark.parametrize("change", ["edit-site", "replace-site", "replace-link"])
def test_rollback_preserves_concurrent_changes(gateway, change):
    run, args, config, site, link, _ = gateway
    assert run("--apply", *args, break_cmd="nginx", during=change).returncode == 57
    assert site.is_file()
    assert link.is_symlink() == (change == "replace-link")
    if change == "edit-site":
        assert site.read_text() == "# kept change"
    else:
        assert site.read_bytes() == config.read_bytes()

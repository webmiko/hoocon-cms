"""Tests for VPS ops scripts (monitor, disk cleanup, cron)."""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent


def test_monitor_health_checks_spa_get_and_disk_free() -> None:
    """Cron monitor must catch half-dead prod (health ok, SPA GET fail) and low disk."""
    text = (ROOT / "scripts" / "monitor-health.sh").read_text(encoding="utf-8")
    assert "api/health" in text
    assert '<div id="root">' in text
    assert "DISK_WARN_PCT" in text
    assert "DISK_WARN_FREE_MB" in text
    assert 'DISK_WARN_PCT="${DISK_WARN_PCT:-80}"' in text
    assert "SPA_MARKER" in text


def test_vps_disk_cleanup_has_modes_and_top_dirs() -> None:
    """Shared cleanup supports light/maintenance/aggressive + du report."""
    text = (ROOT / "scripts" / "vps-disk-cleanup.sh").read_text(encoding="utf-8")
    assert "hoocon_spa" in text
    assert "maintenance" in text
    assert "aggressive" in text
    assert "top disk consumers" in text
    assert "RETENTION_DAYS" in text


def test_vps_free_disk_uses_inline_cleanup_always() -> None:
    """Pre-deploy cleanup is inline SSH (works at 100% full) and always prunes."""
    text = (ROOT / "scripts" / "vps-free-disk.sh").read_text(encoding="utf-8")
    assert 'DISK_MIN_FREE_MB="${DISK_MIN_FREE_MB:-512}"' in text
    assert "docker image prune" in text
    assert "hoocon_spa" in text
    assert "does not need scripts on the" in text or "inline" in text.lower()


def test_deploy_remote_cleans_disk_before_rsync() -> None:
    """Ops scripts must not rsync before disk cleanup (100% full blocks write)."""
    deploy = (ROOT / "scripts" / "deploy-remote.sh").read_text(encoding="utf-8")
    assert "Pre-deploy disk cleanup" in deploy
    assert "Sync ops scripts" in deploy
    assert deploy.index("Pre-deploy disk cleanup") < deploy.index("Sync ops scripts")
    assert "vps-install-cron.sh" in deploy


def test_cron_template_runs_monitor_and_maintenance() -> None:
    """Installed cron covers 5-min health/SPA/disk and weekly maintenance."""
    cron = (ROOT / "deploy/cron/hoocon-vps.cron").read_text(encoding="utf-8")
    assert "monitor-health.sh" in cron
    assert "vps-maintenance.sh" in cron
    assert "*/5" in cron
    install = (ROOT / "scripts" / "vps-install-cron.sh").read_text(encoding="utf-8")
    assert "/etc/cron.d/hoocon" in install
    assert "__DEPLOY_PATH__" in cron


def _bash(script: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / script), *args],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **(env or {})},
        check=False,
    )


def test_env_reader_survives_unquoted_value_with_space(tmp_path: Path) -> None:
    """Regression: `source .env` died on «ADMIN_X=Foo CMS» and stopped nightly backups."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        'ADMIN_TITLE=Hoocon CMS\nDB_USER="quoted"\nDB_NAME=plain\nDB_NAME=last_wins\n',
        encoding="utf-8",
    )
    probe = (
        f'source "{ROOT}/scripts/lib-env.sh"; '
        f'echo "$(hoocon_env_get "{env_file}" DB_USER x)|$(hoocon_env_get "{env_file}" DB_NAME x)'
        f'|$(hoocon_env_get "{env_file}" MISSING dflt)"'
    )
    result = subprocess.run(["bash", "-euo", "pipefail", "-c", probe], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "quoted|last_wins|dflt"


def test_backup_script_does_not_source_env() -> None:
    text = (ROOT / "scripts" / "backup-vps.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "source .env" not in code
    assert "hoocon_env_get" in text


def test_deploy_syncs_every_script_backup_depends_on() -> None:
    """backup-vps.sh sources backup-retention.sh and lib-env.sh; they must reach the VPS."""
    deploy = (ROOT / "scripts" / "deploy-remote.sh").read_text(encoding="utf-8")
    backup = (ROOT / "scripts" / "backup-vps.sh").read_text(encoding="utf-8")
    monitor = (ROOT / "scripts" / "monitor-health.sh").read_text(encoding="utf-8")
    for name in ("backup-retention.sh", "lib-env.sh", "check-backup-fresh.sh"):
        assert name in backup + monitor, name
        assert f"--include='{name}'" in deploy, f"{name} is not synced to the VPS"


def _make_backup(root: Path, name: str, age_hours: float) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    marker = folder / "COMPLETED"
    marker.write_text(name, encoding="utf-8")
    stamp = time.time() - age_hours * 3600
    os.utime(marker, (stamp, stamp))


def test_backup_freshness_check_fails_on_empty_dir(tmp_path: Path) -> None:
    result = _bash("check-backup-fresh.sh", env={"BACKUP_ROOT": str(tmp_path)})
    assert result.returncode == 1
    assert "no COMPLETED backup" in result.stdout


def test_backup_freshness_check_fails_on_incomplete_and_stale(tmp_path: Path) -> None:
    (tmp_path / "20260101T000000Z").mkdir()  # no COMPLETED marker: a half-written run
    _make_backup(tmp_path, "20260102T000000Z", age_hours=30)
    result = _bash("check-backup-fresh.sh", env={"BACKUP_ROOT": str(tmp_path)})
    assert result.returncode == 1
    assert "old" in result.stdout


def test_backup_freshness_check_passes_on_recent_backup(tmp_path: Path) -> None:
    _make_backup(tmp_path, "20260102T000000Z", age_hours=30)
    _make_backup(tmp_path, "20260103T000000Z", age_hours=2)
    result = _bash("check-backup-fresh.sh", env={"BACKUP_ROOT": str(tmp_path)})
    assert result.returncode == 0, result.stdout


def _obscured(value: str) -> str:
    return "OBS_" + base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _offsite_setup(
    tmp_path: Path,
    *,
    s3_env: str,
    docker_exit: int = 0,
    obscure_exit: int = 0,
    obscure_output: str | None = None,
    backup_env: str | None = None,
    fail_on_arg: str | None = None,
) -> tuple[Path, Path, dict[str, str]]:
    """Backup dir with COMPLETED, a fake `docker` that logs argv+env, and an env file."""
    backups = tmp_path / "backups"
    backup_dir = backups / "20260201T030000Z"
    _make_backup(backups, "20260201T030000Z", age_hours=1)
    (backup_dir / "hoocon.dump").write_text("DUMP", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    fake = bin_dir / "docker"
    # Logs argv, RCLONE_ env leakage, stdin given to `rclone obscure -` and, if
    # present, the mounted rclone.conf while the script still has the file.
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import base64, os, sys\n"
        f"log = {str(log)!r}\n"
        f"obscure_exit = {obscure_exit}\n"
        f"obscure_output = {obscure_output!r}\n"
        f"fail_on_arg = {fail_on_arg!r}\n"
        "args = sys.argv[1:]\n"
        "with open(log, 'a', encoding='utf-8') as fh:\n"
        "    fh.write('ARGS: ' + ' '.join(args) + '\\n')\n"
        "    for key, value in os.environ.items():\n"
        "        if key.startswith('RCLONE_'):\n"
        "            fh.write(f'{key}={value}\\n')\n"
        "    if fail_on_arg is not None and fail_on_arg in args:\n"
        "        raise SystemExit(1)\n"
        "    if len(args) >= 2 and args[-2:] == ['obscure', '-']:\n"
        "        raw = sys.stdin.readline().rstrip('\\r\\n')\n"
        "        fh.write('OBSCURE_STDIN:' + raw + '\\n')\n"
        "        if obscure_output is not None:\n"
        "            sys.stdout.write(obscure_output + '\\n')\n"
        "        if obscure_exit != 0:\n"
        "            raise SystemExit(obscure_exit)\n"
        "        if obscure_output is None:\n"
        "            encoded = base64.urlsafe_b64encode(raw.encode()).decode().rstrip('=')\n"
        "            sys.stdout.write('OBS_' + encoded + '\\n')\n"
        "        raise SystemExit(0)\n"
        "    for arg in args:\n"
        "        suffix = ':/config/rclone/rclone.conf:ro'\n"
        "        if arg.endswith(suffix):\n"
        "            host = arg[: -len(suffix)]\n"
        "            mode = os.stat(host).st_mode & 0o777\n"
        "            body = open(host, encoding='utf-8').read()\n"
        "            fh.write(f'CONF_MODE:{mode:o}\\n')\n"
        "            fh.write(f'CONF_PATH:{host}\\n')\n"
        "            fh.write('CONF_BODY_START\\n' + body + 'CONF_BODY_END\\n')\n"
        f"raise SystemExit({docker_exit})\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    env_file = tmp_path / ".env"
    env_file.write_text(s3_env, encoding="utf-8")
    if backup_env is not None:
        backup_env_file = tmp_path / ".env.backup"
        backup_env_file.write_text(backup_env, encoding="utf-8")
        backup_env_file.chmod(0o600)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "BACKUP_ROOT": str(backups),
        "ENV_FILE": str(env_file),
        "MEDIA_PATH": str(tmp_path / "media"),
    }
    return backup_dir, log, env


S3_ENV = (
    "ADMIN_PASSKEY_RP_NAME=HOOCON CMS\n"
    "S3_BACKUP_BUCKET=my-bucket\nS3_BACKUP_ENDPOINT=https://s3.example.test\n"
    "S3_BACKUP_ACCESS_KEY_ID=AKIDEXAMPLE\nS3_BACKUP_SECRET_ACCESS_KEY=s3cr3t-value\n"
    "S3_BACKUP_CRYPT_PASSWORD=crypt-pass-not-secret\n"
)


def test_offsite_skips_quietly_without_bucket(tmp_path: Path) -> None:
    backup, log, env = _offsite_setup(tmp_path, s3_env="ADMIN_PASSKEY_RP_NAME=HOOCON CMS\n")
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0
    assert not log.exists()
    assert not (backup / "OFFSITE_OK").exists()


def test_offsite_uploads_and_marks_ok_without_secrets_in_argv(tmp_path: Path) -> None:
    backup, log, env = _offsite_setup(tmp_path, s3_env=S3_ENV)
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0, result.stderr
    assert (backup / "OFFSITE_OK").read_text(encoding="utf-8").strip() == "20260201T030000Z"
    logged = log.read_text(encoding="utf-8")
    args = [line for line in logged.splitlines() if line.startswith("ARGS:")]
    assert any("copy /backup OFFSITE_CRYPT:20260201T030000Z" in a for a in args)
    assert not any("copy /backup OFFSITE:" in a for a in args)
    assert not any(" delete " in f" {a} " for a in args)
    joined_args = "\n".join(args)
    assert "s3cr3t-value" not in joined_args
    assert "AKIDEXAMPLE" not in joined_args
    assert "crypt-pass-not-secret" not in joined_args
    assert "RCLONE_" not in logged.split("CONF_BODY_START", 1)[0]
    assert "OBSCURE_STDIN:crypt-pass-not-secret" in logged
    assert "CONF_MODE:600" in logged
    conf_path = next(line.removeprefix("CONF_PATH:") for line in logged.splitlines() if line.startswith("CONF_PATH:"))
    assert not Path(conf_path).exists()
    body = logged.split("CONF_BODY_START\n", 1)[1].split("CONF_BODY_END", 1)[0]
    offsite_body = body.split("[OFFSITE]\n", 1)[1].split("\n[OFFSITE_CRYPT]", 1)[0]
    assert "no_check_bucket = true" in offsite_body
    assert "secret_access_key = s3cr3t-value" in offsite_body
    assert "endpoint = https://s3.example.test" in offsite_body
    crypt_body = body.split("[OFFSITE_CRYPT]\n", 1)[1]
    assert "type = crypt" in crypt_body
    assert "remote = OFFSITE:my-bucket/hoocon/db-crypt" in crypt_body
    assert "filename_encryption = standard" in crypt_body
    assert "directory_name_encryption = true" in crypt_body
    assert f"password = {_obscured('crypt-pass-not-secret')}" in crypt_body
    assert "password2" not in crypt_body
    assert "crypt-pass-not-secret" not in body


def test_offsite_includes_crypt_salt_and_keeps_public_media_unencrypted(tmp_path: Path) -> None:
    (tmp_path / "media").mkdir()
    _backup, log, env = _offsite_setup(
        tmp_path,
        s3_env=S3_ENV + "S3_BACKUP_CRYPT_SALT=crypt-salt-not-secret\n",
    )
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0, result.stderr
    logged = log.read_text(encoding="utf-8")
    args = [line for line in logged.splitlines() if line.startswith("ARGS:")]
    body = logged.split("CONF_BODY_START\n", 1)[1].split("CONF_BODY_END", 1)[0]
    crypt_body = body.split("[OFFSITE_CRYPT]\n", 1)[1]
    assert f"password2 = {_obscured('crypt-salt-not-secret')}" in crypt_body
    assert "crypt-salt-not-secret" not in "\n".join(args)
    assert "crypt-salt-not-secret" not in body
    assert "OBSCURE_STDIN:crypt-salt-not-secret" in logged
    assert any("copy /media OFFSITE:my-bucket/hoocon/media" in a for a in args)
    assert not any(" delete " in f" {a} " for a in args)


def test_offsite_rejects_missing_or_blank_crypt_password(tmp_path: Path) -> None:
    missing = S3_ENV.replace("S3_BACKUP_CRYPT_PASSWORD=crypt-pass-not-secret\n", "")
    blank = S3_ENV.replace(
        "S3_BACKUP_CRYPT_PASSWORD=crypt-pass-not-secret",
        "S3_BACKUP_CRYPT_PASSWORD=   ",
    )
    for name, s3_env in (("missing", missing), ("blank", blank)):
        case = tmp_path / name
        case.mkdir()
        backup, log, env = _offsite_setup(case, s3_env=s3_env)
        result = _bash("backup-offsite.sh", env=env)
        assert result.returncode == 1
        assert "S3_BACKUP_CRYPT_PASSWORD" in result.stderr
        assert not log.exists()
        assert not (backup / "OFFSITE_OK").exists()


def test_offsite_fails_closed_when_obscure_fails_or_returns_invalid(tmp_path: Path) -> None:
    cases = (
        ("exit", 1, None),
        ("exit_with_output", 1, "GARBAGE_TOKEN"),
        ("empty", 0, ""),
        ("spaces", 0, "bad token"),
    )
    for name, obscure_exit, obscure_output in cases:
        case = tmp_path / name
        case.mkdir()
        backup, log, env = _offsite_setup(
            case,
            s3_env=S3_ENV,
            obscure_exit=obscure_exit,
            obscure_output=obscure_output,
        )
        result = _bash("backup-offsite.sh", env=env)
        assert result.returncode != 0
        logged = log.read_text(encoding="utf-8")
        assert " copy " not in logged
        assert not (backup / "OFFSITE_OK").exists()


def test_offsite_reads_secrets_from_dedicated_backup_env_file(tmp_path: Path) -> None:
    placeholders = "ADMIN_PASSKEY_RP_NAME=HOOCON CMS\nS3_BACKUP_SECRET_ACCESS_KEY=\nS3_BACKUP_CRYPT_PASSWORD=\n"

    isolated = tmp_path / "isolated"
    isolated.mkdir()
    backup, _log, env = _offsite_setup(isolated, s3_env=placeholders, backup_env=S3_ENV)
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0, result.stderr
    assert (backup / "OFFSITE_OK").exists()
    assert "WARN: offsite: backup secrets found" not in result.stderr
    logged = (isolated / "docker.log").read_text(encoding="utf-8")
    assert "OFFSITE_CRYPT:20260201T030000Z" in logged

    mixing = tmp_path / "mixing"
    mixing.mkdir()
    dot_env = S3_ENV.replace(
        "S3_BACKUP_CRYPT_PASSWORD=crypt-pass-not-secret",
        "S3_BACKUP_CRYPT_PASSWORD=from-dot-env",
    )
    dot_env += "S3_BACKUP_CRYPT_SALT=stale-dot-env-salt\n"
    backup_env = S3_ENV.replace(
        "S3_BACKUP_CRYPT_PASSWORD=crypt-pass-not-secret",
        "S3_BACKUP_CRYPT_PASSWORD=from-backup-env",
    )
    backup, log, env = _offsite_setup(mixing, s3_env=dot_env, backup_env=backup_env)
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0, result.stderr
    assert (backup / "OFFSITE_OK").exists()
    assert "WARN: offsite: backup secrets found" in result.stderr
    logged = log.read_text(encoding="utf-8")
    assert "OBSCURE_STDIN:from-backup-env" in logged
    assert "OBSCURE_STDIN:stale-dot-env-salt" not in logged
    body = logged.split("CONF_BODY_START\n", 1)[1].split("CONF_BODY_END", 1)[0]
    crypt_body = body.split("[OFFSITE_CRYPT]\n", 1)[1]
    assert "password2" not in crypt_body

    empty_primary = tmp_path / "empty-primary"
    empty_primary.mkdir()
    empty_backup_env = S3_ENV.replace(
        "S3_BACKUP_CRYPT_PASSWORD=crypt-pass-not-secret\n",
        "S3_BACKUP_CRYPT_PASSWORD=\n",
    )
    backup, log, env = _offsite_setup(empty_primary, s3_env=S3_ENV, backup_env=empty_backup_env)
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 1
    logged = log.read_text(encoding="utf-8") if log.exists() else ""
    assert " copy " not in logged
    assert not (backup / "OFFSITE_OK").exists()

    fallback = tmp_path / "fallback"
    fallback.mkdir()
    backup, _log, env = _offsite_setup(fallback, s3_env=S3_ENV)
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0, result.stderr
    assert (backup / "OFFSITE_OK").exists()
    assert "WARN: offsite: backup secrets found" in result.stderr

    open_permissions = tmp_path / "open-permissions"
    open_permissions.mkdir()
    backup, _log, env = _offsite_setup(open_permissions, s3_env=placeholders, backup_env=S3_ENV)
    (open_permissions / ".env.backup").chmod(0o644)
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0, result.stderr
    assert (backup / "OFFSITE_OK").exists()
    assert "permissions too open" in result.stderr


def test_unreadable_backup_env_fails_closed_everywhere(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root ignores mode-000 unreadable files")

    offsite_case = tmp_path / "offsite"
    offsite_case.mkdir()
    backup, log, env = _offsite_setup(
        offsite_case,
        s3_env="ADMIN_PASSKEY_RP_NAME=HOOCON CMS\n",
        backup_env=S3_ENV,
    )
    offsite_backup_env = offsite_case / ".env.backup"
    offsite_backup_env.chmod(0o000)
    try:
        result = _bash("backup-offsite.sh", env=env)
        assert result.returncode != 0
        assert ".env.backup" in result.stderr
        assert not log.exists()
        assert not (backup / "OFFSITE_OK").exists()
    finally:
        offsite_backup_env.chmod(0o600)

    vps_case = tmp_path / "vps"
    vps_case.mkdir()
    backup = _run_backup(vps_case, "ADMIN_PASSKEY_RP_NAME=HOOCON CMS\n", backup_env=S3_ENV)
    deploy = backup.parent.parent
    vps_backup_env = deploy / ".env.backup"
    vps_backup_env.chmod(0o000)
    bin_dir = vps_case / "bin"
    run_env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPLOY_PATH": str(deploy),
        "MEDIA_PATH": str(vps_case / "media"),
        "PRIVATE_MEDIA_PATH": str(vps_case / "private_media"),
    }
    try:
        result = subprocess.run(
            ["bash", str(ROOT / "scripts" / "backup-vps.sh")],
            capture_output=True,
            text=True,
            env=run_env,
            check=False,
        )
        assert result.returncode != 0
        assert ".env.backup" in result.stderr
        assert not any((deploy / "backups").glob("*/media.tar.gz"))

        curl = bin_dir / "curl"
        curl.write_text("#!/usr/bin/env bash\nprintf '%s\\n' '<div id=\"root\">'\n", encoding="utf-8")
        curl.chmod(0o755)
        df = bin_dir / "df"
        df.write_text(
            "#!/usr/bin/env bash\n"
            "echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
            "echo '/dev/disk 100000 10000 90000M 10% /'\n",
            encoding="utf-8",
        )
        df.chmod(0o755)
        monitor_log = vps_case / "monitor.log"
        monitor_env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "DEPLOY_PATH": str(deploy),
            "BACKUP_ROOT": str(deploy / "backups"),
            "LOG_FILE": str(monitor_log),
        }
        result = subprocess.run(
            ["bash", str(ROOT / "scripts" / "monitor-health.sh")],
            capture_output=True,
            text=True,
            env=monitor_env,
            check=False,
        )
        assert result.returncode == 1
        assert "FAIL backup unreadable" in monitor_log.read_text(encoding="utf-8")
    finally:
        vps_backup_env.chmod(0o600)


def test_offsite_resolves_relative_backup_dir_and_rejects_missing_dump(tmp_path: Path) -> None:
    relative = tmp_path / "relative"
    relative.mkdir()
    backup, log, env = _offsite_setup(relative, s3_env=S3_ENV)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-offsite.sh"), "20260201T030000Z"],
        cwd=backup.parent,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    logged = log.read_text(encoding="utf-8")
    assert f"{backup.resolve()}:/backup:ro" in logged
    assert (backup / "OFFSITE_OK").exists()

    for name, make_bad in (
        ("missing", lambda path: path.unlink()),
        ("empty", lambda path: path.write_bytes(b"")),
    ):
        case = tmp_path / name
        case.mkdir()
        backup, log, env = _offsite_setup(case, s3_env=S3_ENV)
        make_bad(backup / "hoocon.dump")
        result = _bash("backup-offsite.sh", env=env)
        assert result.returncode == 1
        assert "hoocon.dump" in result.stderr
        logged = log.read_text(encoding="utf-8") if log.exists() else ""
        assert " copy " not in logged
        assert not (backup / "OFFSITE_OK").exists()


def test_offsite_partial_failure_on_media_leaves_no_ok_marker(tmp_path: Path) -> None:
    (tmp_path / "media").mkdir()
    backup, log, env = _offsite_setup(tmp_path, s3_env=S3_ENV, fail_on_arg="/media")
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode != 0
    logged = log.read_text(encoding="utf-8")
    args = [line for line in logged.splitlines() if line.startswith("ARGS:")]
    assert any("copy /backup OFFSITE_CRYPT:20260201T030000Z" in a for a in args)
    assert any("copy /media" in a for a in args)
    assert not (backup / "OFFSITE_OK").exists()


def test_offsite_normalizes_prefix_slashes(tmp_path: Path) -> None:
    _backup, log, env = _offsite_setup(tmp_path, s3_env=S3_ENV + "S3_BACKUP_PREFIX=///hoocon///\n")
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 0, result.stderr
    logged = log.read_text(encoding="utf-8")
    body = logged.split("CONF_BODY_START\n", 1)[1].split("CONF_BODY_END", 1)[0]
    assert "remote = OFFSITE:my-bucket/hoocon/db-crypt" in body
    assert "remote = OFFSITE:my-bucket//hoocon" not in body


def test_offsite_adds_https_to_bare_endpoint_host(tmp_path: Path) -> None:
    """Reg.ru panel shows the endpoint without a scheme; rclone needs one."""
    bare = S3_ENV.replace("https://s3.example.test", "s3.example.test")
    _backup, log, env = _offsite_setup(tmp_path, s3_env=bare)
    assert _bash("backup-offsite.sh", env=env).returncode == 0
    logged = log.read_text(encoding="utf-8")
    body = logged.split("CONF_BODY_START\n", 1)[1].split("CONF_BODY_END", 1)[0]
    assert "endpoint = https://s3.example.test" in body
    assert "endpoint = s3.example.test\n" not in body


def test_offsite_failure_leaves_no_ok_marker_and_exits_nonzero(tmp_path: Path) -> None:
    backup, _log, env = _offsite_setup(tmp_path, s3_env=S3_ENV, docker_exit=1)
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode != 0
    assert not (backup / "OFFSITE_OK").exists()


def test_offsite_rejects_missing_credentials(tmp_path: Path) -> None:
    _backup, log, env = _offsite_setup(tmp_path, s3_env="S3_BACKUP_BUCKET=my-bucket\n")
    result = _bash("backup-offsite.sh", env=env)
    assert result.returncode == 1
    assert "S3_BACKUP_ACCESS_KEY_ID missing" in result.stderr
    assert not log.exists()


def test_freshness_check_requires_offsite_marker_when_asked(tmp_path: Path) -> None:
    _make_backup(tmp_path, "20260203T030000Z", age_hours=1)
    base = {"BACKUP_ROOT": str(tmp_path)}
    assert _bash("check-backup-fresh.sh", env=base).returncode == 0
    missing = _bash("check-backup-fresh.sh", env={**base, "REQUIRE_OFFSITE": "1"})
    assert missing.returncode == 1
    assert "off-site" in missing.stdout
    (tmp_path / "20260203T030000Z" / "OFFSITE_OK").write_text("x", encoding="utf-8")
    assert _bash("check-backup-fresh.sh", env={**base, "REQUIRE_OFFSITE": "1"}).returncode == 0


def test_cron_strip_removes_only_duplicate_hoocon_jobs() -> None:
    """Regression: root crontab ran backup and monitor a second time next to /etc/cron.d."""
    crontab = (
        "# mine\n"
        "MAILTO=ops@example.test\n"
        "15 3 * * * /opt/hoocon/scripts/backup-vps.sh >> /var/log/hoocon-backup.log 2>&1\n"
        "*/5 * * * * HEALTH_URL=http://127.0.0.1:8000/api/health/ /opt/hoocon/scripts/monitor-health.sh\n"
        "0 4 * * * /usr/local/bin/other-job.sh\n"
        "# 0 5 * * * /opt/hoocon/scripts/backup-vps.sh (commented)\n"
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "cron-strip-stray.sh"), "/opt/hoocon"],
        input=crontab,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == (
        "# mine\nMAILTO=ops@example.test\n0 4 * * * /usr/local/bin/other-job.sh\n"
        "# 0 5 * * * /opt/hoocon/scripts/backup-vps.sh (commented)\n"
    )
    assert "backup-offsite.sh" in (ROOT / "scripts" / "deploy-remote.sh").read_text(encoding="utf-8")
    install = (ROOT / "scripts" / "vps-install-cron.sh").read_text(encoding="utf-8")
    assert "cron-strip-stray.sh" in install


def _run_backup(tmp_path: Path, env_text: str, backup_env: str | None = None) -> Path:
    """Run backup-vps.sh against fake docker/tar; return the created backup dir."""
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / ".env").write_text(env_text, encoding="utf-8")
    if backup_env is not None:
        backup_env_file = deploy / ".env.backup"
        backup_env_file.write_text(backup_env, encoding="utf-8")
        backup_env_file.chmod(0o600)
    media = tmp_path / "media"
    media.mkdir()
    (media / "a.jpg").write_text("x", encoding="utf-8")
    private = tmp_path / "private_media"
    private.mkdir()
    (private / "b.pdf").write_text("y", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if args and args[0] == 'compose':\n"
        f"    mode_file = {str(tmp_path / 'dump_mode_during_write')!r}\n"
        "    with open(mode_file, 'w', encoding='utf-8') as fh:\n"
        "        fh.write(f'{os.fstat(1).st_mode & 0o777:o}\\n')\n"
        "    print('DUMP')\n"
        "    raise SystemExit(0)\n"
        "if len(args) >= 2 and args[-2:] == ['obscure', '-']:\n"
        "    sys.stdin.readline()\n"
        "    print('OBS_fake')\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    real_tar = shutil.which("tar", path=os.environ["PATH"])
    assert real_tar is not None
    tar_fake = bin_dir / "tar"
    tar_fake.write_text(
        "#!/usr/bin/env python3\n"
        "import os, subprocess, sys\n"
        f"real_tar = {real_tar!r}\n"
        f"mode_file = {str(tmp_path / 'private_tar_mode_during_write')!r}\n"
        "archive = next((arg for arg in sys.argv[1:] if arg.endswith('private_media.tar.gz')), None)\n"
        "result = subprocess.run([real_tar, *sys.argv[1:]], check=False)\n"
        "if archive and os.path.exists(archive):\n"
        "    mode = os.stat(archive).st_mode & 0o777\n"
        "    with open(mode_file, 'w', encoding='utf-8') as fh:\n"
        "        fh.write(f'{mode:o}\\n')\n"
        "raise SystemExit(result.returncode)\n",
        encoding="utf-8",
    )
    tar_fake.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", 'umask 022; exec bash "$1"', "_", str(ROOT / "scripts" / "backup-vps.sh")],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "DEPLOY_PATH": str(deploy),
            "MEDIA_PATH": str(media),
            "PRIVATE_MEDIA_PATH": str(private),
        },
        check=False,
    )
    assert result.returncode == 0, result.stderr
    (backup,) = (deploy / "backups").iterdir()
    assert (backup / "COMPLETED").exists()
    return backup


def test_backup_and_monitor_respect_dedicated_backup_env_file(tmp_path: Path) -> None:
    backup = _run_backup(tmp_path, "ADMIN_PASSKEY_RP_NAME=HOOCON CMS\n", backup_env=S3_ENV)
    assert not (backup / "media.tar.gz").exists()
    assert (backup / "hoocon.dump").exists()
    assert (backup / "private_media.tar.gz").exists()
    assert (backup / "OFFSITE_OK").exists()

    bin_dir = tmp_path / "bin"
    curl = bin_dir / "curl"
    curl.write_text("#!/usr/bin/env bash\nprintf '%s\\n' '<div id=\"root\">'\n", encoding="utf-8")
    curl.chmod(0o755)
    df = bin_dir / "df"
    df.write_text(
        "#!/usr/bin/env bash\n"
        "echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
        "echo '/dev/disk 100000 10000 90000M 10% /'\n",
        encoding="utf-8",
    )
    df.chmod(0o755)

    deploy = backup.parent.parent
    monitor_log = tmp_path / "monitor.log"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPLOY_PATH": str(deploy),
        "BACKUP_ROOT": str(deploy / "backups"),
        "LOG_FILE": str(monitor_log),
    }

    (backup / "OFFSITE_OK").unlink()
    missing = subprocess.run(
        ["bash", str(ROOT / "scripts" / "monitor-health.sh")],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert missing.returncode == 1
    assert "FAIL backup" in monitor_log.read_text(encoding="utf-8")

    (backup / "OFFSITE_OK").write_text(backup.name, encoding="utf-8")
    present = subprocess.run(
        ["bash", str(ROOT / "scripts" / "monitor-health.sh")],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert present.returncode == 0, present.stderr
    assert "OK backup" in monitor_log.read_text(encoding="utf-8")


def test_backup_keeps_local_media_tar_without_s3(tmp_path: Path) -> None:
    backup = _run_backup(tmp_path, "ADMIN_PASSKEY_RP_NAME=HOOCON CMS\n")
    assert (backup / "media.tar.gz").exists()
    assert (backup / "private_media.tar.gz").exists()


def test_backup_sets_mode_600_on_db_dump_and_private_media_without_window(tmp_path: Path) -> None:
    backup = _run_backup(tmp_path, "ADMIN_PASSKEY_RP_NAME=HOOCON CMS\n")
    assert (tmp_path / "dump_mode_during_write").read_text(encoding="utf-8").strip() == "600"
    assert (tmp_path / "private_tar_mode_during_write").read_text(encoding="utf-8").strip() == "600"
    assert (backup / "hoocon.dump").stat().st_mode & 0o777 == 0o600
    assert (backup / "private_media.tar.gz").stat().st_mode & 0o777 == 0o600


def test_backup_skips_local_media_tar_when_s3_configured(tmp_path: Path) -> None:
    """Media is copied to S3 incrementally; three nightly 12 GB tars would fill the disk."""
    backup = _run_backup(tmp_path, S3_ENV)
    assert not (backup / "media.tar.gz").exists()
    assert (backup / "private_media.tar.gz").exists()
    assert (backup / "hoocon.dump").exists()

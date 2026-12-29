"""scripts/sync-manual-pdfs.sh: локальные PDF мануалов → прод с fail-closed проверкой.

Скрипт гоняется с реальным verify_manual_pdfs, реальным приватным staging +
манифестом sha256 и заглушками ssh/rsync только на сетевой границе (плюс отдельный
тест на реальный rsync между локальными каталогами).
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import yaml

from tests.test_pdf_verify import make_actuator_passport, make_pdf_bytes

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sync-manual-pdfs.sh"

_SSH_STUB = """#!/usr/bin/env bash
echo "ssh $*" >> "$CALLS"
if [[ "$*" == *"bash -s"* ]]; then
  BODY="$(cat)"
  printf '%s\n' "$BODY" >> "$CALLS"
  if [[ "$BODY" == *"attach_manual_pdfs"* ]]; then
    if [[ -n "${SSH_ATTACH_EXIT:-}" && "${SSH_ATTACH_EXIT}" != "0" ]]; then
      echo "ssh: connection reset during attach" >&2
      exit "${SSH_ATTACH_EXIT}"
    fi
    echo "DAMU manuals=1 created=1 updated=2 skipped=5"
    echo "PASSPORT manuals=8 created=0 updated=0 skipped=8"
    if [[ "${SSH_OMIT_SYNCED_MARKER:-0}" != "1" ]]; then
      echo "Manual PDFs synced."
    fi
  fi
fi
"""

_RSYNC_STUB = """#!/usr/bin/env bash
echo "rsync $*" >> "$CALLS"
if [[ -n "${STAGE_CAPTURE:-}" ]]; then
  # Copy the staged source directory (second-to-last argument) so tests inspect exact synced bytes.
  ARGS=("$@")
  SRC_ARG="${ARGS[$((${#ARGS[@]} - 2))]}"
  rm -rf "$STAGE_CAPTURE"
  cp -Rp "${SRC_ARG%/}" "$STAGE_CAPTURE"
fi
exit "${RSYNC_EXIT:-0}"
"""


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _valid_da8_passport() -> bytes:
    # Source: RU/DA8MU-A_AS.pdf -> 8 Nm, 0.8 m2, < 55 s (95°), 24 V, IP44, 4.5 W / 1 W.
    return make_actuator_passport(
        sku="DA8MU24-A",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=8,
        damper_area="0,8",
        running_time="< 55 с (95°)",
        ip_rating="IP44",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )


def _bad_sa7_passport() -> bytes:
    # Audit H-2 defect: SA7MU24-DS with < 45 s instead of canonical < 30 s (RU/SA7MU-DS.pdf p.2).
    return make_actuator_passport(
        sku="SA7MU24-DS",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=7,
        damper_area="0,7",
        running_time="< 45 с (95°)",
        ip_rating="IP54",
        power_work="5 Вт",
        power_hold="1 Вт",
    )


def _setup(tmp_path: Path) -> tuple[dict[str, str], Path, Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exec(bin_dir / "ssh", _SSH_STUB)
    _write_exec(bin_dir / "rsync", _RSYNC_STUB)
    manuals = tmp_path / "manuals"
    for sub in ("RU", "EN", "паспорт изделия"):
        (manuals / sub).mkdir(parents=True)
    pdf = manuals / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf"
    da8_bytes = _valid_da8_passport()
    pdf.write_bytes(da8_bytes)
    old = time.time() - 3600
    os.utime(pdf, (old, old))
    passports_manifest = tmp_path / "passports-manifest.json"
    passports_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "rel_path": "паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
                        "sha256": hashlib.sha256(da8_bytes).hexdigest(),
                        "sku_code": "DA8MU24-A",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    calls = tmp_path / "calls.log"
    stage_capture = tmp_path / "staged"
    # pytest-cov env makes subprocess python write statement-only data that
    # cannot be combined with the branch run («Can't combine … branch data»).
    inherited = {k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE_", "COVERAGE_"))}
    env = {
        **inherited,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALLS": str(calls),
        "STAGE_CAPTURE": str(stage_capture),
        "MANUALS_DIR": str(manuals),
        "MANUALS_STATE_DIR": str(tmp_path / "state"),
        "MANUALS_PASSPORTS_MANIFEST": str(passports_manifest),
        "SSH_HOST": "stub-host",
        "DEPLOY_PATH": "/opt/hoocon",
    }
    return env, pdf, calls, stage_capture


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _calls(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_sync_stages_verified_bytes_and_attaches_via_manifest(tmp_path: Path) -> None:
    """Заливается только staging с .verify-manifest.json; чужой PDF в RU/ не грузится; exec -T закрывает stdin."""
    env, _pdf, calls, stage_capture = _setup(tmp_path)
    manuals = Path(env["MANUALS_DIR"])
    rogue_ru = manuals / "RU" / "Договор_Иванов.pdf"
    rogue_ru.write_bytes(make_pdf_bytes([["Договор с ПДн"]]))
    old = time.time() - 3600
    os.utime(rogue_ru, (old, old))

    result = _run(env)
    assert result.returncode == 0, result.stderr
    log = _calls(calls)
    assert "stub-host:/var/www/hoocon/manuals-src/" in log
    assert "rsync -rptz --delay-updates" in log
    assert "--chmod=" not in log
    assert " -rltz " not in log
    assert "--delete" not in log
    assert "--rsync-path=flock -w 60 -- '/var/www/hoocon/manuals-src/.sync.lock' rsync" in log
    assert "find '/var/www/hoocon/manuals-src' -name '.~tmp~'" in log
    assert "exec -T web test -d /app/manuals-src/RU </dev/null" in log
    assert (
        "attach_manual_pdfs --dir /app/manuals-src --manifest /app/manuals-src/.verify-manifest.json "
        "--skip-category </dev/null"
    ) in log
    assert "обновлено/создано PDF на сайте — 3" in result.stdout

    # Only verified passport + manifest exist in staged upload — never RU/Договор_Иванов.pdf.
    staged_pdfs = sorted(str(p.relative_to(stage_capture)) for p in stage_capture.rglob("*.pdf"))
    assert staged_pdfs == ["паспорт изделия/DA8MU24-A — паспорт (RU).pdf"]
    # L3 regression: staged PDF preserves source mtime so incremental rsync skips unchanged files.
    src_mtime = (manuals / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf").stat().st_mtime
    dst_mtime = (stage_capture / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf").stat().st_mtime
    assert abs(src_mtime - dst_mtime) < 1.0
    manifest = json.loads((stage_capture / ".verify-manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 1
    assert manifest["files"][0]["rel_path"] == "паспорт изделия/DA8MU24-A — паспорт (RU).pdf"

    # Real local-to-local rsync check with system rsync (M8 regression: no invalid openrsync flags).
    real_rsync = shutil.which("rsync")
    assert real_rsync is not None
    dst = tmp_path / "real-mirror"
    dst.mkdir()
    rr = subprocess.run(
        [real_rsync, "-rptz", "--delay-updates", f"{stage_capture}/", f"{dst}/"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert rr.returncode == 0, rr.stderr
    assert (dst / ".verify-manifest.json").is_file()
    assert (dst / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf").is_file()


def test_sync_blocks_discrepant_passport_and_writes_reports(tmp_path: Path) -> None:
    """Паспорт с расходящимся ТТХ (H-2 SA7MU 45 с вместо 30 с) блокирует rsync/ssh и пишется в JSON-отчёт."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    bad_bytes = _bad_sa7_passport()
    rel = "паспорт изделия/SA7MU24-DS — паспорт (RU).pdf"
    bad = Path(env["MANUALS_DIR"]) / rel
    bad.write_bytes(bad_bytes)
    old = time.time() - 3600
    os.utime(bad, (old, old))
    pm_path = Path(env["MANUALS_PASSPORTS_MANIFEST"])
    pm_doc = json.loads(pm_path.read_text(encoding="utf-8"))
    pm_doc["entries"].append(
        {"rel_path": rel, "sha256": hashlib.sha256(bad_bytes).hexdigest(), "sku_code": "SA7MU24-DS"},
    )
    pm_path.write_text(json.dumps(pm_doc), encoding="utf-8")

    report_file = tmp_path / "custom-report.json"
    result = _run(env, "--report-json", str(report_file))
    assert result.returncode != 0
    assert _calls(calls) == ""
    assert not (tmp_path / "state" / "manual-pdfs.sync-stamp").exists()
    assert "SA7MU24-DS" in result.stdout
    assert "running_time" in result.stdout

    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert report["counts"]["errors"] == 1
    assert report["errors"][0]["sku_code"] == "SA7MU24-DS"
    assert report["errors"][0]["issues"][0]["field"] == "running_time"


def test_sync_blocks_corrupt_pdf_and_rogue_br_spoof_fail_closed(tmp_path: Path) -> None:
    """Битый PDF, чужой файл в паспортах или поддельный «кронштейн» в RU/ блокируют заливку."""
    env, pdf, calls, _cap = _setup(tmp_path)
    pdf.write_bytes(b"%PDF-1.4\ntruncated-garbage")
    old = time.time() - 3600
    os.utime(pdf, (old, old))

    assert _run(env).returncode != 0
    assert _calls(calls) == ""
    assert not (tmp_path / "state" / "manual-pdfs.sync-stamp").exists()

    # Restore valid passport, drop rogue BR-spoofing PDF into RU/.
    pdf.write_bytes(_valid_da8_passport())
    os.utime(pdf, (old, old))
    rogue_br = Path(env["MANUALS_DIR"]) / "RU" / "Договор кронштейн Иванов.pdf"
    rogue_br.write_bytes(make_pdf_bytes([["Договор с клиентом"]]))
    os.utime(rogue_br, (old, old))

    blocked = _run(env)
    assert blocked.returncode != 0
    assert _calls(calls) == ""


def test_sync_allowlist_passes_default_and_blocks_strict(tmp_path: Path) -> None:
    """sha256 allowlist пропускает известное легаси в обычном режиме, но --strict блокирует."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    sa7_bytes = _bad_sa7_passport()
    rel = "паспорт изделия/SA7MU24-DS — паспорт (RU).pdf"
    bad = Path(env["MANUALS_DIR"]) / rel
    bad.write_bytes(sa7_bytes)
    old = time.time() - 3600
    os.utime(bad, (old, old))

    allow_file = tmp_path / "allow.json"
    allow_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "groups": {"H-2": "test H-2 legacy"},
                "entries": [
                    {
                        "rel_path": rel,
                        "sha256": hashlib.sha256(sa7_bytes).hexdigest(),
                        "fields": ["running_time"],
                        "group": "H-2",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    # Also approve SA7MU24-DS in the passports manifest (Layer A) so Layer B allowlist vs --strict is tested.
    pm_path = Path(env["MANUALS_PASSPORTS_MANIFEST"])
    pm_doc = json.loads(pm_path.read_text(encoding="utf-8"))
    pm_doc["entries"].append(
        {"rel_path": rel, "sha256": hashlib.sha256(sa7_bytes).hexdigest(), "sku_code": "SA7MU24-DS"},
    )
    pm_path.write_text(json.dumps(pm_doc), encoding="utf-8")
    env_allow = {**env, "MANUALS_ALLOWLIST": str(allow_file)}

    strict_res = _run(env_allow, "--strict")
    assert strict_res.returncode != 0
    assert _calls(calls) == ""

    default_res = _run(env_allow)
    assert default_res.returncode == 0, default_res.stderr
    assert "attach_manual_pdfs" in _calls(calls)


def test_sync_blocks_unapproved_passport_modification_even_with_valid_text(tmp_path: Path) -> None:
    """H1 regression: изменённый паспорт с валидными ТТХ (визуальная подмена) блокируется без манифеста."""
    env, pdf, calls, _cap = _setup(tmp_path)
    pdf.write_bytes(_valid_da8_passport() + b"\n%unreviewed-edit")
    old = time.time() - 3600
    os.utime(pdf, (old, old))

    blocked = _run(env)
    assert blocked.returncode != 0
    assert "unapproved_passport" in blocked.stdout
    assert _calls(calls) == ""


def test_verify_only_checks_without_ssh_or_stamp_and_works_via_relative_path(tmp_path: Path) -> None:
    """M2 regression: --verify-only работает по относительному пути из scripts/, без ssh/rsync и stamp."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    report_path = tmp_path / "verify-only.json"
    res = subprocess.run(
        ["bash", "./sync-manual-pdfs.sh", "--verify-only", "--report-json", str(report_path)],
        cwd=str(ROOT / "scripts"),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert _calls(calls) == ""
    assert not (tmp_path / "state" / "manual-pdfs.sync-stamp").exists()
    assert json.loads(report_path.read_text(encoding="utf-8"))["ok"] is True


def test_if_changed_skips_unchanged_and_waits_for_settle_or_future_mtime(tmp_path: Path) -> None:
    """launchd пропускает без изменений, ждёт settle и не обходит ожидание при mtime из будущего (L4)."""
    env, pdf, calls, _cap = _setup(tmp_path)
    assert _run(env).returncode == 0
    calls.unlink()

    unchanged = _run(env, "--if-changed")
    assert unchanged.returncode == 0, unchanged.stderr
    assert _calls(calls) == ""

    v2_bytes = _valid_da8_passport() + b"\n%v2"
    pdf.write_bytes(v2_bytes)
    pm_path = Path(env["MANUALS_PASSPORTS_MANIFEST"])
    pm_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "rel_path": "паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
                        "sha256": hashlib.sha256(v2_bytes).hexdigest(),
                        "sku_code": "DA8MU24-A",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    fresh = _run(env, "--if-changed")
    assert fresh.returncode == 0, fresh.stderr
    assert _calls(calls) == ""

    future = time.time() + 3600
    os.utime(pdf, (future, future))
    future_run = _run(env, "--if-changed")
    assert future_run.returncode == 0, future_run.stderr
    assert "mtime в будущем" in future_run.stdout
    assert _calls(calls) == ""

    old = time.time() - 3600
    os.utime(pdf, (old, old))
    settled = _run(env, "--if-changed")
    assert settled.returncode == 0, settled.stderr
    assert "attach_manual_pdfs" in _calls(calls)


def test_failed_rsync_ssh_or_missing_completion_marker_never_stamps(tmp_path: Path) -> None:
    """H5 regression: сбой rsync/SSH или выход ssh без 'Manual PDFs synced.' не ставят отметку."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    failed_rsync = _run({**env, "RSYNC_EXIT": "23"})
    assert failed_rsync.returncode != 0
    assert "attach_manual_pdfs" not in _calls(calls)
    assert not (tmp_path / "state" / "manual-pdfs.sync-stamp").exists()

    calls.unlink()
    failed_ssh = _run({**env, "SSH_ATTACH_EXIT": "255"})
    assert failed_ssh.returncode != 0
    assert "attach_manual_pdfs" in _calls(calls)
    assert not (tmp_path / "state" / "manual-pdfs.sync-stamp").exists()

    calls.unlink()
    truncated_ssh = _run({**env, "SSH_OMIT_SYNCED_MARKER": "1"})
    assert truncated_ssh.returncode != 0
    assert not (tmp_path / "state" / "manual-pdfs.sync-stamp").exists()

    calls.unlink()
    retry = _run(env, "--if-changed")
    assert retry.returncode == 0, retry.stderr
    assert "attach_manual_pdfs" in _calls(calls)


def test_lock_kernel_flock_contention_and_sigkill_auto_release(tmp_path: Path) -> None:
    """H4/M3/L1 regression: kernel fcntl.flock blocks with 75 (0 for --if-changed) and auto-releases on SIGKILL."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    state_dir = Path(env["MANUALS_STATE_DIR"])
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_file = state_dir / "manual-pdfs.sync.lock"

    # Spawn a real holder process that acquires fcntl.flock, then gets SIGKILL'd.
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import fcntl, os, sys, time; "
                "fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o600); "
                "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); "
                "print('LOCKED', flush=True); "
                "time.sleep(60)"
            ),
            str(lock_file),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "LOCKED"

        manual_blocked = _run(env)
        assert manual_blocked.returncode == 75
        assert _calls(calls) == ""

        watcher_skip = _run(env, "--if-changed")
        assert watcher_skip.returncode == 0
        assert _calls(calls) == ""
    finally:
        holder.send_signal(signal.SIGKILL)
        holder.wait(timeout=10)

    # After SIGKILL, OS kernel immediately released the flock — zero stale lock or race.
    reclaimed = _run(env)
    assert reclaimed.returncode == 0, reclaimed.stderr
    assert "attach_manual_pdfs" in _calls(calls)


def test_missing_verifier_python_fails_closed(tmp_path: Path) -> None:
    """Недоступный Python-верификатор никогда не пропускает проверку молча."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    res = _run({**env, "MANUALS_PYTHON": str(tmp_path / "nonexistent-python")})
    assert res.returncode != 0
    assert _calls(calls) == ""


def test_dry_run_is_read_only_and_executes_valid_remote_bash_with_or_without_manifest(tmp_path: Path) -> None:
    """H2/L1 regression: --dry-run не пишет на VPS, а удалённый bash передаёт чистые argv (без лишних кавычек)."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    deploy_dir = tmp_path / "remote-deploy"
    deploy_dir.mkdir()
    docker_argv_log = tmp_path / "docker-argv.log"

    # Replace ssh stub with one that ACTUALLY EXECUTES the remote bash script against a stub `docker` binary.
    bin_dir = Path(env["PATH"].split(":")[0])
    _write_exec(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
printf '%s\\n' "---" >> "{docker_argv_log}"
for arg in "$@"; do
  printf 'ARG:[%s]\\n' "$arg" >> "{docker_argv_log}"
done
if [[ "$*" == *"test -d /app/manuals-src/RU"* ]]; then
  exit 0
fi
if [[ "$*" == *"test -f /app/manuals-src/.verify-manifest.json"* ]]; then
  [[ "${{REMOTE_HAS_MANIFEST:-0}}" == "1" ]] && exit 0 || exit 1
fi
echo "[dry-run] Manual PDFs synced."
""",
    )
    _write_exec(
        bin_dir / "ssh",
        """#!/usr/bin/env bash
echo "ssh $*" >> "$CALLS"
if [[ "$*" == *"bash -s"* ]]; then
  bash -s
fi
""",
    )

    env_real = {**env, "DEPLOY_PATH": str(deploy_dir)}
    # Case 1: VPS already has .verify-manifest.json (after first sync) -> H2 previously passed literal `"--manifest`.
    res_with = _run({**env_real, "REMOTE_HAS_MANIFEST": "1"}, "--dry-run")
    assert res_with.returncode == 0, res_with.stderr + res_with.stdout
    argv_with = docker_argv_log.read_text(encoding="utf-8")
    assert "ARG:[--manifest]" in argv_with
    assert "ARG:[/app/manuals-src/.verify-manifest.json]" in argv_with
    assert 'ARG:["--manifest]' not in argv_with
    assert "ARG:[--dry-run]" in argv_with

    # Case 2: Fresh VPS without .verify-manifest.json -> runs without --manifest.
    docker_argv_log.unlink()
    res_without = _run({**env_real, "REMOTE_HAS_MANIFEST": "0"}, "--dry-run")
    assert res_without.returncode == 0, res_without.stderr + res_without.stdout
    argv_without = docker_argv_log.read_text(encoding="utf-8")
    assert "ARG:[--manifest]" not in argv_without
    assert "ARG:[--dry-run]" in argv_without

    log = _calls(calls)
    assert "rsync " not in log
    assert "mkdir -p" not in log
    assert "flock " not in log
    assert not (tmp_path / "state" / "manual-pdfs.sync-stamp").exists()


def test_prod_web_mounts_manuals_mirror_read_only() -> None:
    """attach_manual_pdfs на проде читает зеркало из /app/manuals-src."""
    compose = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    assert "/var/www/hoocon/manuals-src:/app/manuals-src:ro" in compose["services"]["web"]["volumes"]
    deploy = (ROOT / "scripts" / "deploy-remote.sh").read_text(encoding="utf-8")
    assert "WWW_MANUALS:-/var/www/hoocon/manuals-src" in deploy
    assert "'${WWW_MANUALS}'" in deploy


def test_manual_deploy_syncs_pdfs_after_smoke() -> None:
    """Ручной деплой с машины, где есть _инструкции-pdf, заодно заливает PDF."""
    deploy = (ROOT / "scripts" / "deploy-to-vps.sh").read_text(encoding="utf-8")
    assert deploy.index("SPA GET ok") < deploy.index("./scripts/sync-manual-pdfs.sh")
    assert deploy.index("./scripts/sync-manual-pdfs.sh") < deploy.index("Manual deploy OK")


def test_sync_rejects_shell_metacharacters_spaces_and_bad_ssh_host(tmp_path: Path) -> None:
    """H-1 regression: openrsync strips quotes in --rsync-path; unsafe WWW_MANUALS/DEPLOY_PATH/SSH_HOST fail closed."""
    env, _pdf, calls, _cap = _setup(tmp_path)

    for bad_www in (
        "/tmp/my manuals/$HOME;whoami",
        "/var/www/hoocon manuals",
        "/tmp/$(id)",
        "/var/www/../etc",
        "relative/path",
    ):
        res = _run({**env, "WWW_MANUALS": bad_www})
        assert res.returncode != 0, f"expected rejection for WWW_MANUALS={bad_www!r}"
        assert "недопустимые символы в WWW_MANUALS" in res.stderr, res.stderr
        assert _calls(calls) == ""

    for bad_deploy in ("/opt/hoocon;id", "/opt/hoo con", "/opt/../etc", "relative"):
        res = _run({**env, "DEPLOY_PATH": bad_deploy})
        assert res.returncode != 0, f"expected rejection for DEPLOY_PATH={bad_deploy!r}"
        assert "недопустимые символы в DEPLOY_PATH" in res.stderr, res.stderr
        assert _calls(calls) == ""

    for bad_host in ("-oProxyCommand=id", "host;id", "user@host name", "host$(id)"):
        res = _run({**env, "SSH_HOST": bad_host})
        assert res.returncode != 0, f"expected rejection for SSH_HOST={bad_host!r}"
        assert "недопустимые символы в SSH_HOST" in res.stderr, res.stderr
        assert _calls(calls) == ""

    # Verify real system rsync (preferring /usr/bin/rsync openrsync on macOS) + fake ssh argv.
    real_rsync = "/usr/bin/rsync" if Path("/usr/bin/rsync").exists() else shutil.which("rsync")
    assert real_rsync is not None
    ssh_argv_log = tmp_path / "real-rsync-ssh-argv.log"
    fake_ssh = tmp_path / "fake-ssh-argv.sh"
    _write_exec(
        fake_ssh,
        f'#!/usr/bin/env bash\nfor a in "$@"; do printf "ARG:[%s]\\n" "$a" >> "{ssh_argv_log}"; done\nexit 1\n',
    )
    probe_src = tmp_path / "probe-src"
    probe_src.mkdir()
    (probe_src / "a.pdf").write_bytes(b"%PDF-1.4\n")
    valid_www = "/var/www/hoocon/manuals-src"
    subprocess.run(
        [
            real_rsync,
            "-rptz",
            "--delay-updates",
            f"--rsync-path=flock -w 60 -- '{valid_www}/.sync.lock' rsync",
            "-e",
            str(fake_ssh),
            f"{probe_src}/",
            f"stub-host:{valid_www}/",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    argv_text = ssh_argv_log.read_text(encoding="utf-8")
    assert "ARG:[stub-host]" in argv_text
    assert f"{valid_www}/.sync.lock" in argv_text
    assert f"ARG:[{valid_www}/]" in argv_text


def test_caller_env_overrides_deploy_env_file(tmp_path: Path) -> None:
    """M-3 regression: .local/deploy.env supplies defaults without clobbering explicit caller env vars."""
    env, _pdf, calls, _cap = _setup(tmp_path)
    deploy_env = tmp_path / "deploy.env"
    deploy_env.write_text(
        "SSH_HOST=hoocon-prod-should-not-win\n"
        "DEPLOY_PATH=/opt/prod-should-not-win\n"
        "WWW_MANUALS=/var/www/from-deploy-env\n",
        encoding="utf-8",
    )
    # Caller explicitly sets SSH_HOST and DEPLOY_PATH (in _setup), leaves WWW_MANUALS unset -> deploy.env fills it.
    env_with_file = {**env, "MANUALS_DEPLOY_ENV_FILE": str(deploy_env)}
    env_with_file.pop("WWW_MANUALS", None)
    res = _run(env_with_file)
    assert res.returncode == 0, res.stderr
    log = _calls(calls)
    assert "stub-host:/var/www/from-deploy-env/" in log
    assert "hoocon-prod-should-not-win" not in log
    assert "cd '/opt/hoocon'" in log
    assert "/opt/prod-should-not-win" not in log


def test_deploy_to_vps_caller_env_overrides_deploy_env_file(tmp_path: Path) -> None:
    """R-5 regression: deploy-to-vps.sh preserves explicit caller env over .local/deploy.env."""
    deploy_env = tmp_path / "deploy.env"
    deploy_env.write_text(
        "SSH_HOST=hoocon-prod-should-not-win\nDEPLOY_PATH=/opt/prod-should-not-win\nDOCKER_PLATFORM=linux/arm64\n",
        encoding="utf-8",
    )
    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("COV_CORE_", "COVERAGE_")) and k not in {"DOCKER_PLATFORM", "DEPLOY_IMAGE"}
    }
    env = {
        **inherited,
        "DEPLOY_ENV_FILE": str(deploy_env),
        "SSH_HOST": "staging-host",
        "DEPLOY_PATH": "/opt/staging",
        "SMOKE_HOST": "staging-host",
    }
    res = subprocess.run(
        ["bash", str(ROOT / "scripts" / "deploy-to-vps.sh"), "--dry-run", "--skip-checks"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "Manual deploy → staging-host (/opt/staging)" in res.stdout
    assert "Platform: linux/arm64" in res.stdout
    assert "hoocon-prod-should-not-win" not in res.stdout
    assert "/opt/prod-should-not-win" not in res.stdout


def test_deploy_to_vps_forwards_manuals_env_and_deploy_env_file_to_sync(tmp_path: Path) -> None:
    """С-4 regression: deploy-to-vps.sh preserves MANUALS_* caller env and forwards DEPLOY_ENV_FILE."""
    sandbox = tmp_path / "repo"
    scripts_dir = sandbox / "scripts"
    scripts_dir.mkdir(parents=True)
    (sandbox / "frontend" / "dist").mkdir(parents=True)
    manuals_dir = sandbox / "_инструкции-pdf"
    manuals_dir.mkdir()

    shutil.copy2(ROOT / "scripts" / "deploy-to-vps.sh", scripts_dir / "deploy-to-vps.sh")
    (scripts_dir / "deploy-remote.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (scripts_dir / "deploy-remote.sh").chmod(0o755)

    captured = tmp_path / "sync-env.txt"
    sync_stub = scripts_dir / "sync-manual-pdfs.sh"
    sync_stub.write_text(
        "#!/usr/bin/env bash\n"
        f"cat > {shlex.quote(str(captured))} <<EOF\n"
        "MANUALS_ALLOWLIST=${MANUALS_ALLOWLIST:-}\n"
        "MANUALS_INSTRUCTIONS_MANIFEST=${MANUALS_INSTRUCTIONS_MANIFEST:-}\n"
        "MANUALS_PASSPORTS_MANIFEST=${MANUALS_PASSPORTS_MANIFEST:-}\n"
        "MANUALS_STATE_DIR=${MANUALS_STATE_DIR:-}\n"
        "MANUALS_PYTHON=${MANUALS_PYTHON:-}\n"
        "MANUALS_DEPLOY_ENV_FILE=${MANUALS_DEPLOY_ENV_FILE:-}\n"
        "WWW_MANUALS=${WWW_MANUALS:-}\n"
        "EOF\n",
        encoding="utf-8",
    )
    sync_stub.chmod(0o755)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for tool, body in (
        ("git", "echo deadbeef1234"),
        ("docker", 'if [[ "${1:-}" == "image" ]]; then echo linux/amd64; fi; exit 0'),
        ("ssh", "exit 0"),
        ("curl", "echo '<div id=\"root\"></div>'"),
    ):
        p = fake_bin / tool
        p.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        p.chmod(0o755)

    deploy_env = tmp_path / "staging.env"
    deploy_env.write_text(
        "SSH_HOST=staging-host\n"
        "DEPLOY_PATH=/opt/staging\n"
        "SMOKE_HOST=staging-host\n"
        "WWW_MANUALS=/var/www/staging-manuals\n"
        "MANUALS_ALLOWLIST=/from-file/allowlist.json\n"
        "MANUALS_INSTRUCTIONS_MANIFEST=/from-file/instr.json\n"
        "MANUALS_PASSPORTS_MANIFEST=/from-file/pass.json\n"
        "MANUALS_STATE_DIR=/from-file/state\n"
        "MANUALS_PYTHON=/from-file/python\n",
        encoding="utf-8",
    )

    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("COV_CORE_", "COVERAGE_", "MANUALS_", "SSH_HOST", "DEPLOY_", "SMOKE_", "WWW_MANUALS"))
    }
    env = {
        **inherited,
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DEPLOY_ENV_FILE": str(deploy_env),
        "MANUALS_DIR": str(manuals_dir),
        "MANUALS_ALLOWLIST": "/from-caller/allowlist.json",
        "MANUALS_INSTRUCTIONS_MANIFEST": "/from-caller/instr.json",
        "MANUALS_PASSPORTS_MANIFEST": "/from-caller/pass.json",
        "MANUALS_STATE_DIR": "/from-caller/state",
        "MANUALS_PYTHON": "/from-caller/python",
    }
    res = subprocess.run(
        ["bash", str(scripts_dir / "deploy-to-vps.sh"), "--skip-checks", "--skip-frontend"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    got = dict(line.split("=", 1) for line in captured.read_text(encoding="utf-8").splitlines())
    assert got["MANUALS_ALLOWLIST"] == "/from-caller/allowlist.json"
    assert got["MANUALS_INSTRUCTIONS_MANIFEST"] == "/from-caller/instr.json"
    assert got["MANUALS_PASSPORTS_MANIFEST"] == "/from-caller/pass.json"
    assert got["MANUALS_STATE_DIR"] == "/from-caller/state"
    assert got["MANUALS_PYTHON"] == "/from-caller/python"
    assert got["MANUALS_DEPLOY_ENV_FILE"] == str(deploy_env)
    assert got["WWW_MANUALS"] == "/var/www/staging-manuals"

"""Build the integrated Windows candidate after verified local gates."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command, log, env=None):
    with log.open("w", encoding="utf-8") as output:
        subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            check=True,
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gates", type=Path, required=True)
    parser.add_argument("--revision", choices=["r2", "r4", "r5", "r6", "r7", "r7-hotfix1", "r7-hotfix2", "r7-hotfix3", "r7-hotfix4", "r7-hotfix5", "r7-hotfix6"])
    args = parser.parse_args()
    gates = json.loads(args.gates.read_text(encoding="utf-8"))
    required = {
        "backend",
        "frontend",
        "ruff",
        "compose",
        "portal_regression",
        "visual",
        "preservation",
        "migrations",
    }
    if any(gates["checks"].get(key) != "passed" for key in required):
        raise RuntimeError("Required local gates are not all green")
    sources = gates["source_sha256"]
    if (
        gates["commit"]
        != subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
    ):
        raise RuntimeError("Commit changed after validation")

    def verify_sources():
        for name, expected in sources.items():
            if digest(ROOT / name) != expected:
                raise RuntimeError(f"Changed after validation: {name}")

    verify_sources()
    version = (ROOT / "VERSION.txt").read_text().strip()
    if version != "0.7.1-engineering":
        raise RuntimeError("Only the integrated 0.7.1 candidate is authorized")
    name = f"ThermoPower-{version}-integrated"
    if args.revision:
        name += "-" + args.revision
    destination = ROOT / "engineering" / name
    archive = Path(str(destination) + ".zip")
    if destination.exists() or archive.exists():
        raise FileExistsError("Candidate already exists; preserve previous packages")
    # Keep dependency-license paths below Windows MAX_PATH during PyInstaller collection.
    work = Path(os.environ.get("THERMOPOWER_PACKAGE_WORK", ROOT / "build")) / ("pkg-" + datetime.now(UTC).strftime("%m%d-%H%M%S"))
    work.mkdir(parents=True, exist_ok=False)
    manifest = json.dumps(sources, sort_keys=True, indent=2)
    metadata = {
        "version": version,
        "revision": args.revision,
        "production_baseline_sha256": digest(
            ROOT / "build/integrated-071/preservation.json"
        ),
        "commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "build_date": datetime.now(UTC).isoformat(),
        "source_dirty": bool(
            subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)
        ),
        "source_manifest_sha256": hashlib.sha256(manifest.encode()).hexdigest(),
        "physical_validation": "integrated_AT4532_GPM_pending_bench_validation",
    }
    if args.revision in {"r7-hotfix1", "r7-hotfix2", "r7-hotfix3", "r7-hotfix4", "r7-hotfix5", "r7-hotfix6"}:
        metadata["physical_validation"] = "WH-XL-32_GPM_integrated_hotfix_pending_bench_validation"
    info = work / "build-info.json"
    info.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    # Reviewable source diff stays with internal validation, outside the client ZIP.
    (work / "SOURCE-DIFF.patch").write_bytes(
        subprocess.check_output(["git", "diff", "--binary", "HEAD"], cwd=ROOT)
    )
    run([sys.executable, "scripts/build-user-guide.py"], work / "user-guide.log")
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--distpath",
            str(work / "dist"),
            "--workpath",
            str(work / "pyinstaller"),
            "thermopower.spec",
        ],
        work / "build.log",
        {**os.environ, "THERMOPOWER_PACKAGE_BUILD_INFO": str(info)},
    )
    # Inspect bundled Python modules as well as loose files.
    from PyInstaller.archive.readers import ZlibArchiveReader

    bundled = ZlibArchiveReader(str(work / "pyinstaller/thermopower/PYZ-00.pyz"))
    for module in (
        "app.adapters.specific",
        "app.adapters.transports",
        "app.core.physical_trace",
        "app.services.physical_diagnostic",
        "app.engineering.at4532_repeated_celsius",
        "app.engineering.local_diagnostic",
        "app.services.storage_health",
        "app.services.storage_diagnostic",
        "app.adapters.usb_identity",
        "app.services.result_publication",
        "app.services.portal_configuration",
        "app.api.share_routes",
        "app.core.migration_backup",
        "app.services.source_availability",
        "app.services.session_recovery",
        "app.services.instance_guard",
        "app.services.recovery_continuity",
        "app.api.recovery_routes",
    ):
        if module not in bundled.toc:
            raise RuntimeError(
                f"Required production/engineering module missing: {module}"
            )
    if args.revision in {"r7", "r7-hotfix1", "r7-hotfix2", "r7-hotfix3", "r7-hotfix4", "r7-hotfix5", "r7-hotfix6"} and "app.adapters.wh_xl32" not in bundled.toc:
        raise RuntimeError("WH-XL-32 driver missing")
    staging = work / "dist/ThermoPowerMonitor"
    if args.revision == "r7-hotfix6" and (
        "app.services.offline_report" not in bundled.toc
        or not (staging / "_internal/app/services/offline_report.html").is_file()
    ):
        raise RuntimeError("Offline HTML renderer or template missing from package")
    if not (staging / "_internal/alembic/versions/0015_session_recovery.py").is_file():
        raise RuntimeError("Session recovery migration missing from package")
    samples = staging / "_internal/matplotlib/mpl-data/sample_data"
    if samples.exists():
        if samples.resolve() != (
            staging.resolve() / "_internal/matplotlib/mpl-data/sample_data"
        ):
            raise RuntimeError("Unexpected sample-data directory")
        shutil.rmtree(samples)
    shutil.copy2(info, staging / "build-info.json")
    readme = {
        "r4": "INTEGRATED_R4_071.md",
        "r5": "INTEGRATED_R5_071.md",
        "r6": "INTEGRATED_R6_071.md",
        "r7": "INTEGRATED_R7_071.md",
        "r7-hotfix1": "R7_HOTFIX1.md",
        "r7-hotfix2": "R7_HOTFIX2.md",
        "r7-hotfix3": "R7_HOTFIX3.md",
        "r7-hotfix4": "R7_HOTFIX4.md",
        "r7-hotfix5": "R7_HOTFIX5.md",
        "r7-hotfix6": "R7_HOTFIX6.md",
    }.get(args.revision, "INTEGRATED_CANDIDATE_071.md")
    shutil.copy2(ROOT / "docs" / readme, staging / "LEIA-ME.md")
    if args.revision in {"r5", "r6", "r7", "r7-hotfix1", "r7-hotfix2", "r7-hotfix3", "r7-hotfix4", "r7-hotfix5", "r7-hotfix6"}:
        shutil.copytree(ROOT / "frontend/dist-portal", staging / "portal-viewer")
        shutil.copy2(
            staging / "portal-viewer/portal.html", staging / "portal-viewer/index.html"
        )
    if args.revision:
        shutil.copy2(ROOT / "docs/INTEGRATED_R2_071.md", staging / "LEIA-ME-R2.md")
        shutil.copy2(ROOT / "docs/CORPORATE_IDENTITY_071.md", staging)
        shutil.copy2(ROOT / "docs/DEMO_INSTANCE_071.md", staging)
    if args.revision in {"r7", "r7-hotfix1", "r7-hotfix2", "r7-hotfix3", "r7-hotfix4", "r7-hotfix5", "r7-hotfix6"}:
        for file in ("docs/WH_XL32_MODBUS.md", "docs/PORTABLE_WINDOWS.md",
                     "scripts/Iniciar-ThermoPower-R7.bat", "scripts/diagnose-wh-xl32.ps1"):
            shutil.copy2(ROOT / file, staging)
    if args.revision in {"r6", "r7", "r7-hotfix1", "r7-hotfix2", "r7-hotfix3", "r7-hotfix4", "r7-hotfix5", "r7-hotfix6"}:
        shutil.copy2(ROOT / "docs/SESSION_RECOVERY_071.md", staging)
        shutil.copy2(ROOT / "docs/INTEGRATED_R5_071.md", staging)
    if args.revision in {"r7-hotfix1", "r7-hotfix2", "r7-hotfix3", "r7-hotfix4", "r7-hotfix5", "r7-hotfix6"}:
        shutil.copy2(ROOT / "scripts/Criar-Atalho-ThermoPower.ps1", staging)
    shutil.copy2(ROOT / "build/user-guide.pdf", staging / "Manual do Usuario.pdf")
    (staging / "SOURCE-SHA256.json").write_bytes(manifest.encode("utf-8"))
    (staging / "VALIDATION.json").write_text(
        json.dumps(gates["validation"], indent=2), encoding="utf-8"
    )
    shutil.copy2(ROOT / "scripts/characterize-at4532-repeated-celsius.ps1", staging)
    shutil.copy2(ROOT / "scripts/export-local-diagnostic.ps1", staging)
    smoke_data = work / "tool-help-smoke"
    run(
        [
            str(staging / "ThermoPowerMonitor.exe"),
            "--characterize-at4532-repeated-celsius",
            "--help",
        ],
        work / "tool-help-smoke.log",
        {
            **os.environ,
            "THERMOPOWER_APP_DATA_DIR": str(smoke_data),
            "THERMOPOWER_NO_BROWSER": "1",
        },
    )
    run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts/smoke-windows-package.ps1"),
            "-Executable",
            str(staging / "ThermoPowerMonitor.exe"),
            "-PackageEnvironment",
            "engineering",
        ],
        work / "smoke.log",
    )
    offline_output = work / "offline-diagnostic-smoke.zip"
    run(
        [
            str(staging / "ThermoPowerMonitor.exe"),
            "--export-local-diagnostic",
            "--app-data",
            str(work / "offline-smoke"),
            "--output",
            str(offline_output),
        ],
        work / "offline-smoke.log",
    )
    with zipfile.ZipFile(offline_output) as diagnostic:
        if diagnostic.testzip() is not None:
            raise RuntimeError("Offline diagnostic ZIP is corrupt")
        status = json.loads(diagnostic.read("evidence-status.json"))
        if "offline export" not in status["sections"]["runtime"]:
            raise RuntimeError("Offline collection did not disclose missing runtime")
        if "storage-state.json" not in diagnostic.namelist():
            raise RuntimeError("Storage diagnostic missing")
    # Alembic can compile migration sources when the packaged smoke starts.
    # Ship the reviewed .py files. Remove their derived caches before hashing.
    migrations = (staging / "_internal/alembic").resolve()
    for cache in migrations.rglob("__pycache__"):
        if not cache.resolve().is_relative_to(migrations):
            raise RuntimeError("Unexpected migration cache path")
        for compiled in cache.glob("*.pyc"):
            source = cache.parent / (compiled.name.split(".")[0] + ".py")
            if not source.is_file():
                raise RuntimeError(f"Migration source missing for {compiled.name}")
            compiled.unlink()
        cache.rmdir()
    for p in staging.rglob("*"):
        if p.is_file() and (
            p.suffix.lower()
            in {
                ".db",
                ".sqlite",
                ".sqlite3",
                ".csv",
                ".xlsx",
                ".log",
                ".ndjson",
                ".bak",
            }
            or p.name in {".env", "PRIMEIRO-ACESSO.txt"}
            or "seed-ux-demo" in p.name
        ):
            raise RuntimeError(f"Unexpected packaged data: {p.name}")
    packaged = {
        p.relative_to(staging).as_posix(): digest(p)
        for p in sorted(staging.rglob("*"))
        if p.is_file()
    }
    (staging / "SHA256SUMS.txt").write_text(
        "".join(f"{value}  {name}\n" for name, value in packaged.items()),
        encoding="utf-8",
    )
    temporary = work / "verified.zip"
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zipped:
        for p in sorted(staging.rglob("*")):
            if p.is_file():
                zipped.write(p, p.relative_to(staging).as_posix())
    extracted = work / "extracted"
    with zipfile.ZipFile(temporary) as zipped:
        if set(zipped.namelist()) != set(packaged) | {"SHA256SUMS.txt"}:
            raise RuntimeError("ZIP file set differs")
        for name in zipped.namelist():
            if not (extracted / name).resolve().is_relative_to(extracted.resolve()):
                raise RuntimeError("Unsafe ZIP path")
        zipped.extractall(extracted)
    for name, expected in packaged.items():
        if digest(extracted / name) != expected:
            raise RuntimeError(f"Extracted file hash mismatch: {name}")
    verify_sources()
    copy_destination = (
        "\\\\?\\" + str(destination.resolve()) if os.name == "nt" else destination
    )
    shutil.copytree(staging, copy_destination)
    shutil.copy2(temporary, archive)
    checksum = digest(archive)
    Path(str(archive) + ".sha256").write_text(
        f"{checksum}  {archive.name}\n", encoding="utf-8"
    )
    result = {
        "zip": str(archive),
        "bytes": archive.stat().st_size,
        "sha256": checksum,
        "metadata": metadata,
        "smoke": str(work / "smoke.log"),
        "extracted": str(extracted),
    }
    (work / "package-result.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

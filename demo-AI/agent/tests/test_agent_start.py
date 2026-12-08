import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name == "nt", reason="VM startup runs on Linux")
@pytest.mark.parametrize("compatibility_flag", [True, False])
def test_vm_start_requires_no_product_checkout(tmp_path, compatibility_flag):
    root = Path(__file__).resolve().parents[2]
    script = tmp_path / "scripts/start-production.sh"
    script.parent.mkdir()
    shutil.copyfile(root / "scripts/start-production.sh", script)
    (tmp_path / "agent").mkdir()
    (tmp_path / ".env").write_text(
        "API_TOKEN=test-agent\nBRIDGE_TOKEN=test-bridge\nWATCHDOG_PRODUCT_SERVICES=true\nLEGACY_MISSION_ENABLED=true\n"
        "UNATTENDED_MODE=false\nAUTO_APPROVE=false\nAUTO_APPROVE_LOW_RISK=false\n"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        '#!/bin/bash\nprintf "%s:%s:%s:%s:%s:%s:%s\\n" "${PWD##*/}" "$WATCHDOG_PRODUCT_SERVICES" '
        '"$LEGACY_MISSION_ENABLED" "$LIVING_SYSTEM_ENABLED" "$UNATTENDED_MODE" "$AUTO_APPROVE" '
        '"$AUTO_APPROVE_LOW_RISK" >> "$TEST_TRACE"\n'
    )
    curl = bin_dir / "curl"
    curl.write_text('#!/bin/bash\nprintf "%s\\n" "${@: -1}" >> "$TEST_TRACE"\nprintf "{}\\n"\n')
    docker.chmod(0o755)
    curl.chmod(0o755)
    trace = tmp_path / "trace"
    subprocess.run(
        ["bash", str(script), *(["--agent-only"] if compatibility_flag else [])],
        check=True, capture_output=True,
        env={**os.environ, "TEST_TRACE": str(trace), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
    )
    recorded = trace.read_text()
    assert "http://127.0.0.1:8080/health" in recorded and "http://127.0.0.1:3100/" in recorded
    assert "agent:false:false:false:false:false:false" in recorded
    assert "127.0.0.1:3000" not in recorded
    assert not (tmp_path / "product").exists()


@pytest.mark.parametrize("filename", ["systemd/cloudops-agent.service", "cloud-init.yaml"])
def test_vm_service_does_not_start_product_or_legacy_loops(filename):
    root = Path(__file__).resolve().parents[2]
    script = (root / "deploy/vm" / filename).read_text()
    assert "product/docker-compose.yml" not in script
    assert script.count("LEGACY_MISSION_ENABLED=false LIVING_SYSTEM_ENABLED=false WATCHDOG_PRODUCT_SERVICES=false") == 2

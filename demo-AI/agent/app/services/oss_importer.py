"""Import open-source repos into vendor/ with LICENSE attribution."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import OssPackage, utcnow

LICENSE_FILES = ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING", "LICENCE")
GITHUB_REPO = re.compile(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,100})/?")


def _detect_spdx(text: str) -> str:
    upper = text.upper()
    mapping = [
        ("MIT LICENSE", "MIT"),
        ("APACHE LICENSE", "Apache-2.0"),
        ("GNU GENERAL PUBLIC LICENSE", "GPL-3.0-or-later"),
        ("GNU LESSER GENERAL PUBLIC LICENSE", "LGPL-3.0-or-later"),
        ("BSD 3-CLAUSE", "BSD-3-Clause"),
        ("BSD 2-CLAUSE", "BSD-2-Clause"),
        ("MOZILLA PUBLIC LICENSE", "MPL-2.0"),
        ("ISC LICENSE", "ISC"),
    ]
    for needle, spdx in mapping:
        if needle in upper:
            return spdx
    if "PERMISSION IS HEREBY GRANTED, FREE OF CHARGE" in upper:
        return "MIT"
    return "UNKNOWN"


def import_github_repo(
    db: Session,
    *,
    url: str,
    product_id: int | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    match = GITHUB_REPO.fullmatch(url)
    if not match:
        return {"ok": False, "error": "Use a public HTTPS GitHub repository URL."}
    owner, repository = match.groups()
    repository = repository.removesuffix(".git")
    if repository in {"", ".", ".."}:
        return {"ok": False, "error": "Repository name is invalid."}
    url = f"https://github.com/{owner}/{repository}.git"
    root = settings.data_path if not settings.legacy_mission_enabled else settings.repo_root
    vendor = root / "vendor" / "oss"
    vendor.mkdir(parents=True, exist_ok=True)

    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name or repository).strip(".-")[:60] or "oss-pkg"
    with tempfile.TemporaryDirectory(prefix=f".{slug}-", dir=vendor) as work:
        checkout = Path(work) / "checkout"
        git_env = {"PATH": os.defpath, "HOME": work, "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"}
        try:
            proc = subprocess.run(
                ["git", "-c", "http.followRedirects=false", "clone", "--depth", "1", "--", url, str(checkout)],
                capture_output=True, timeout=90, check=False, env=git_env,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {"ok": False, "error": "Could not fetch the public repository."}
        if proc.returncode != 0:
            return {"ok": False, "error": "Could not fetch the public repository."}
        dest = vendor / Path(work).name[1:]
        checkout.rename(dest)

    license_path = ""
    spdx = "UNKNOWN"
    for fname in LICENSE_FILES:
        candidate = dest / fname
        if not candidate.is_symlink() and candidate.is_file():
            license_path = str(candidate.relative_to(root))
            with candidate.open(encoding="utf-8", errors="ignore") as handle:
                spdx = _detect_spdx(handle.read(100_000))
            break

    # Attribution file
    notice = dest.parent / f"{dest.name}.NOTICE.AI-COMPANY.md"
    with notice.open("x", encoding="utf-8") as handle:
        handle.write(
            f"# Vendored by CloudOps AI Company\n\n"
            f"- Source: {url}\n- SPDX: {spdx}\n- Imported: {utcnow().isoformat()}\n"
            "- Keep upstream LICENSE intact. Do not strip copyright headers.\n"
        )

    pkg = OssPackage(
        product_id=product_id,
        name=slug,
        source_url=url,
        local_path=str(dest.relative_to(root)),
        license_spdx=spdx,
        license_text_path=license_path,
        meta={"clone_ok": True},
    )
    db.add(pkg)
    db.commit()
    db.refresh(pkg)
    return {
        "ok": True,
        "id": pkg.id,
        "name": pkg.name,
        "local_path": pkg.local_path,
        "license_spdx": pkg.license_spdx,
        "license_text_path": pkg.license_text_path,
    }

"""Import release-only macOS signing secrets into a disposable CI keychain. Never log them."""

from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

REQUIRED = (
    "AMPLIFIER_CERTIFICATE_P12",
    "AMPLIFIER_CERTIFICATE_PASSWORD",
    "AMPLIFIER_SIGNING_IDENTITY",
    "AMPLIFIER_NOTARY_KEY_P8",
    "AMPLIFIER_NOTARY_KEY_ID",
    "AMPLIFIER_NOTARY_ISSUER_ID",
)
PROFILE_NAME = "reach-release"


def _run(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        # security/notarytool diagnostics may echo inputs; keep those out of CI logs.
        raise RuntimeError(f"{args[0]} failed while configuring signing (exit {result.returncode})")
    return result.stdout


def _root() -> Path:
    return Path(os.environ["RUNNER_TEMP"]) / "reach-signing"


def cleanup(root: Path | None = None) -> None:
    target = root or _root()
    if not target.is_dir():
        return
    previous = target / "previous-keychains.json"
    if previous.exists():
        _run("security", "list-keychains", "-d", "user", "-s", *json.loads(previous.read_text()))
    keychain = target / "release.keychain-db"
    if keychain.exists():
        _run("security", "delete-keychain", str(keychain))
    shutil.rmtree(target)


def setup(root: Path | None = None) -> dict[str, str]:
    missing = [name for name in REQUIRED if not os.environ.get(name)]
    if missing:
        raise SystemExit(
            "Signed releases require signing/notarization secrets in the signing environment: "
            + ", ".join(missing)
        )
    target = root or _root()
    if target.exists():
        raise SystemExit("Signing directory already exists; clean the previous setup first.")
    target.mkdir(mode=0o700)
    previous = [
        line.strip().strip('"')
        for line in _run("security", "list-keychains", "-d", "user").splitlines()
        if line.strip()
    ]
    (target / "previous-keychains.json").write_text(json.dumps(previous))
    keychain = str(target / "release.keychain-db")
    password = secrets.token_urlsafe(48)
    p12 = target / "certificate.p12"
    p12.write_bytes(base64.b64decode(os.environ["AMPLIFIER_CERTIFICATE_P12"], validate=True))
    p12.chmod(0o600)
    key = target / "notary.p8"
    key.write_text(os.environ["AMPLIFIER_NOTARY_KEY_P8"])
    key.chmod(0o600)
    try:
        _run("security", "create-keychain", "-p", password, keychain)
        _run("security", "set-keychain-settings", "-lut", "21600", keychain)
        _run("security", "unlock-keychain", "-p", password, keychain)
        _run(
            "security",
            "import",
            str(p12),
            "-k",
            keychain,
            "-P",
            os.environ["AMPLIFIER_CERTIFICATE_PASSWORD"],
            "-T",
            "/usr/bin/codesign",
        )
        _run("security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:", "-s", "-k", password, keychain)
        _run("security", "list-keychains", "-d", "user", "-s", keychain, *previous)
        _run(
            "xcrun",
            "notarytool",
            "store-credentials",
            PROFILE_NAME,
            "--keychain",
            keychain,
            "--key",
            str(key),
            "--key-id",
            os.environ["AMPLIFIER_NOTARY_KEY_ID"],
            "--issuer",
            os.environ["AMPLIFIER_NOTARY_ISSUER_ID"],
        )
    finally:
        p12.unlink(missing_ok=True)
        key.unlink(missing_ok=True)
    exported = {
        "AMPLIFIER_SIGNING_KEYCHAIN": keychain,
        "AMPLIFIER_NOTARY_PROFILE": PROFILE_NAME,
    }
    github_env = os.environ.get("GITHUB_ENV")
    if github_env:
        with open(github_env, "a", encoding="utf-8") as output:
            for env_name, env_value in exported.items():
                output.write(f"{env_name}={env_value}\n")
    return exported


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["cleanup"]:
        cleanup()
        return 0
    if args:
        raise SystemExit("Usage: python3 platforms/macos/ci_signing.py [cleanup]")
    setup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

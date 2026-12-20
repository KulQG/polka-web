"""One-time account proof using a challenge installed through the hosting panel."""

import hashlib
import hmac
import os
import re
import subprocess
import tempfile
from pathlib import Path


def verify():
    expected = os.environ.get("CHALLENGE_SHA256", "").strip()
    private_key = os.environ.get("SSH_PRIVATE_KEY", "")
    user = os.environ.get("SSH_USER", "")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
        raise RuntimeError("Configure the hosting account name")
    if not re.fullmatch(r"[a-f0-9]{64}", expected) or not private_key:
        raise RuntimeError("The panel challenge and project key must be configured")
    scan = subprocess.run(
        ["ssh-keyscan", "-T", "8", "-t", "ed25519", "-p", "22", "polka-nn.ru"],
        capture_output=True, text=True, timeout=15,
    )
    candidates = {
        fields[2] for line in scan.stdout.splitlines()
        if len(fields := line.split()) == 3
        and fields[:2] == ["polka-nn.ru", "ssh-ed25519"]
        and re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", fields[2])
    }
    if scan.returncode != 0 or len(candidates) != 1:
        raise RuntimeError("Expected one ED25519 candidate from the hosting endpoint")
    entry = "polka-nn.ru ssh-ed25519 " + candidates.pop()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        key = root / "project-key"
        known = root / "candidate-host"
        key.write_text(private_key.rstrip() + "\n", encoding="ascii")
        key.chmod(0o600)
        known.write_text(entry + "\n", encoding="ascii")
        options = [
            "ssh", "-T", "-F", "/dev/null", "-p", "22", "-i", str(key),
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "IdentityAgent=none", "-o", "ForwardAgent=no",
            "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
            "-o", "PreferredAuthentications=publickey", "-o", "HostKeyAlgorithms=ssh-ed25519",
            "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={known}",
            "-o", "ConnectTimeout=10", "--", f"{user}@polka-nn.ru", "polka-verify",
        ]
        result = subprocess.run(options, stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
        if result.returncode or len(result.stdout) > 1024:
            message = (result.stdout + result.stderr).decode("utf-8", errors="replace").lower()
            service_disabled = any(phrase in message for phrase in (
                "ssh access is disabled", "shell access is disabled", "ssh is disabled",
                "shell access is not enabled", "ssh access is not available",
                "ssh-доступ недоступен", "доступ по ssh недоступен", "ssh недоступен",
                "доступ по ssh отключен", "доступ по ssh отключён", "ssh-доступ отключен",
                "на вашем тарифе", "на данном тарифе", "на этом тарифе",
            ))
            if service_disabled:
                raise RuntimeError("The hosting service reports disabled SSH or a tariff restriction")
            category = next((label for phrase, label in (
                (b"Permission denied", "public-key authentication rejected"),
                (b"Host key verification failed", "candidate host key changed"),
                (b"No such file", "restricted command file missing"),
                (b"Connection closed", "connection closed"),
                (b"command not found", "restricted command unavailable"),
            ) if phrase in result.stderr), "restricted command failed")
            raise RuntimeError(f"Account confirmation failed ({result.returncode}, {category})")
        if not hmac.compare_digest(hashlib.sha256(result.stdout).hexdigest(), expected):
            raise RuntimeError("The server did not return the independently installed challenge")
    print("The panel account challenge matched. No permanent host trust was changed.")
    print(entry)


if __name__ == "__main__":
    try:
        verify()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))

"""Signed, hash-chained decision receipts.

Each receipt is canonical JSON signed with Ed25519. ``prev_hash`` links it to the previous receipt, so deleting,
reordering or editing any receipt breaks verification. ``verify_ledger`` needs only the ledger file and the public key;
an auditor can run it without access to the warehouse.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

GENESIS = "0" * 64


def canonical_bytes(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


class KeyStore:
    """The signing key lives in the workspace's evidence/keys directory (never committed)."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        priv = self.dir / "signing.key"
        if not priv.exists():
            key = Ed25519PrivateKey.generate()
            priv.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
            os.chmod(priv, 0o600)
            (self.dir / "signing.pub").write_bytes(key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        self.private = serialization.load_pem_private_key(priv.read_bytes(), password=None)
        self.public_pem = (self.dir / "signing.pub").read_bytes()
        self.key_id = sha256(self.public_pem)[:16]


class Ledger:
    def __init__(self, path: Path, keys: KeyStore):
        self.path = Path(path)
        self.keys = keys

    def _tail(self) -> tuple[int, str]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return 0, GENESIS
        last = self.path.read_text().strip().splitlines()[-1]
        rec = json.loads(last)
        return int(rec["receipt_id"].split("-")[1]), rec["hash"]

    def append(self, kind: str, actor: str, action: str, subject: str, outcome: str, policy_sha256: str,
               evidence: dict | None = None, extra: dict | None = None) -> dict:
        seq, prev = self._tail()
        body = {
            "receipt_id": f"R-{seq + 1:06d}", "ts": datetime.now(UTC).isoformat(timespec="seconds"), "kind": kind,
            "actor": actor, "action": action, "subject": subject, "outcome": outcome,
            "policy_sha256": policy_sha256, "evidence_sha256": sha256(canonical_bytes(evidence or {})),
            "key_id": self.keys.key_id, "prev_hash": prev, **(extra or {}),
        }
        body["signature"] = base64.b64encode(self.keys.private.sign(canonical_bytes(body))).decode()
        body["hash"] = sha256(canonical_bytes(body))
        with self.path.open("a") as f:
            f.write(json.dumps(body, sort_keys=True) + "\n")
        return body

    def all(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]


def verify_ledger(path: Path, public_pem: bytes, expected_policy: set[str] | None = None) -> dict:
    """Return {"ok": bool, "count": n, "errors": [...]}. Checks signature, hash, chain and numbering."""
    pub = serialization.load_pem_public_key(public_pem)
    if not isinstance(pub, Ed25519PublicKey):
        raise TypeError("the ledger public key must be Ed25519")
    errors: list[str] = []
    prev = GENESIS
    lines = [ln for ln in Path(path).read_text().splitlines() if ln.strip()] if Path(path).exists() else []
    for i, line in enumerate(lines, 1):
        rec = json.loads(line)
        rid = rec.get("receipt_id", f"line {i}")
        if rid != f"R-{i:06d}":
            errors.append(f"{rid}: out of sequence (expected R-{i:06d})")
        h = rec.pop("hash", None)
        if h != sha256(canonical_bytes(rec)):
            errors.append(f"{rid}: hash mismatch (receipt edited)")
        sig = rec.pop("signature", "")
        try:
            pub.verify(base64.b64decode(sig), canonical_bytes(rec))
        except (InvalidSignature, ValueError):
            errors.append(f"{rid}: signature invalid")
        if rec.get("prev_hash") != prev:
            errors.append(f"{rid}: chain broken (prev_hash does not match the previous receipt)")
        if expected_policy is not None and rec.get("policy_sha256") not in expected_policy:
            errors.append(f"{rid}: signed under an unknown policy {str(rec.get('policy_sha256'))[:12]}")
        prev = h
    return {"ok": not errors, "count": len(lines), "errors": errors}

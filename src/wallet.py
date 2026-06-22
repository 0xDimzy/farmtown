#!/usr/bin/env python3
"""
wallet.py — Solana wallet loader + ed25519 signing (multi-format)

Loads wallet from .env WALLET_PRIVATE_KEY in any of:
  1. Base58 string (88 chars) — Phantom / Solflare export
  2. JSON array of bytes (64 nums full, 32 seed) — Solana CLI / web3.js
  3. JSON array of hex strings e.g. ["0x12", ...]
  4. Hex string (no prefix, 64 or 128 chars)
  5. Hex with 0x prefix (130 chars)
  6. Base64 string (88 chars)

Supports ed25519 signing (used for FarmTown SIWS challenge).
"""

import base64 as _b64
import os
import re

import base58
import nacl.signing


_keypair = None
_public_key_string = None


def parse_secret_key(raw):
    """Auto-detect format and decode private key string into 64-byte secretKey."""
    if not raw or not isinstance(raw, str):
        raise ValueError("WALLET_PRIVATE_KEY is empty")
    s = raw.strip()
    if not s:
        raise ValueError("WALLET_PRIVATE_KEY is whitespace only")

    # Format 2/3: JSON array
    if s.startswith("["):
        import json
        try:
            arr = json.loads(s)
        except json.JSONDecodeError as e:
            raise ValueError(f"Failed to parse JSON array: {e}") from e
        if not isinstance(arr, list) or len(arr) == 0:
            raise ValueError("JSON must be a non-empty array")
        if isinstance(arr[0], str):
            # hex-string array
            bytes_out = []
            for b in arr:
                h = b[2:] if b.lower().startswith("0x") else b
                n = int(h, 16)
                if n < 0 or n > 255:
                    raise ValueError(f"Invalid byte in hex array: {b}")
                bytes_out.append(n)
            return _finalize(bytes(bytes_out), "JSON hex-string array")
        if not all(isinstance(n, int) and 0 <= n <= 255 for n in arr):
            raise ValueError("Numeric array must contain integers 0-255")
        return _finalize(bytes(arr), "JSON numeric array")

    # Format 5: hex with 0x prefix
    if s.startswith(("0x", "0X")):
        return _finalize(_hex_to_bytes(s[2:]), "0x-prefixed hex")

    # Format 4: hex without prefix (length 64 or 128)
    if re.fullmatch(r"[0-9a-fA-F]+", s):
        if len(s) in (64, 128):
            return _finalize(_hex_to_bytes(s), "plain hex")

    # Format 6: base64 (44-88 chars)
    if re.fullmatch(r"[A-Za-z0-9+/]+=*", s) and 44 <= len(s) <= 88:
        try:
            buf = _b64.b64decode(s, validate=True)
            if len(buf) in (32, 64):
                return _finalize(buf, "base64")
        except Exception:
            pass

    # Format 1: base58
    if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]+", s):
        try:
            dec = base58.b58decode(s)
            if len(dec) in (32, 64):
                return _finalize(dec, "base58")
        except Exception as e:
            raise ValueError(f"Base58 decode failed: {e}") from e

    raise ValueError(
        f"Could not detect WALLET_PRIVATE_KEY format. Got {len(s)} chars starting with \"{s[:4]}...\". "
        "Supported: base58 (88 chars), JSON array [12,34,...], hex (64 or 128 chars), "
        "0x-prefixed hex, base64."
    )


def _hex_to_bytes(hex_str):
    if len(hex_str) % 2 != 0:
        raise ValueError(f"Hex string length must be even, got {len(hex_str)}")
    try:
        return bytes.fromhex(hex_str)
    except ValueError as e:
        raise ValueError(f"Invalid hex: {e}") from e


def _finalize(b, fmt_label):
    """Normalize decoded bytes to 64-byte secretKey (seed || pubkey)."""
    if len(b) == 32:
        # Seed only — derive pubkey and concat
        sk = nacl.signing.SigningKey(b)
        full = b + bytes(sk.verify_key)
        print(f"[WALLET] detected format: {fmt_label} (32-byte seed, expanded to 64)")
        return full
    if len(b) == 64:
        print(f"[WALLET] detected format: {fmt_label} (64-byte full secret)")
        return b
    raise ValueError(f"Decoded secret key is {len(b)} bytes; expected 32 or 64")


def load_wallet():
    """Load + cache keypair from .env."""
    global _keypair, _public_key_string
    if _keypair is not None:
        return _keypair

    pk = os.environ.get("WALLET_PRIVATE_KEY")
    addr = os.environ.get("WALLET_ADDRESS")
    if not pk:
        raise ValueError(
            "WALLET_PRIVATE_KEY missing in .env\n"
            "Paste your wallet private key into /root/farmtown-bot/.env line \"WALLET_PRIVATE_KEY=...\"\n"
            "Supported formats:\n"
            "  • Base58 string (88 chars) — Phantom/Solflare export\n"
            "  • JSON array [12,34,...] — Solana CLI export\n"
            "  • Hex string (128 chars, no prefix) — generic\n"
            "  • Hex with 0x prefix (130 chars)\n"
            "  • Base64 string (88 chars) — some wallets"
        )

    secret = parse_secret_key(pk)

    # Derive pubkey
    sk = nacl.signing.SigningKey(secret[:32])
    derived_pub = bytes(sk.verify_key)
    full_secret = secret[:32] + derived_pub

    # Sanity: if 64-byte input had inconsistent pubkey, fall back to seed-derivation
    if len(secret) == 64:
        # Compare last 32 bytes vs derived
        if secret[32:] != derived_pub:
            print("[WALLET] secretKey[32..64] does not match pubkey from seed; re-deriving from first 32 bytes as seed")
            full_secret = secret[:32] + derived_pub

    _keypair = nacl.signing.SigningKey(full_secret[:32])
    _public_key_string = base58.b58encode(bytes(_keypair.verify_key)).decode("ascii")
    print(f"[WALLET] loaded {_public_key_string[:4]}...{_public_key_string[-4:]}")
    return _keypair


def get_public_key():
    if _public_key_string is None:
        load_wallet()
    return _public_key_string


def sign_message(message):
    """Sign UTF-8 message (str or bytes) with wallet. Returns base58-encoded signature."""
    kp = load_wallet()
    if isinstance(message, str):
        msg = message.encode("utf-8")
    elif isinstance(message, (bytes, bytearray, memoryview)):
        msg = bytes(message)
    else:
        raise TypeError(f"signMessage: unsupported message type {type(message).__name__}")
    sig = kp.sign(msg)  # detached signature (nacl.signing.SigningKey.sign returns Signature object)
    # In PyNaCl, .sign() returns nacl.signing.Signature which has .signature property (raw 64 bytes)
    sig_bytes = sig.signature if hasattr(sig, "signature") else bytes(sig)
    return base58.b58encode(sig_bytes).decode("ascii")


def reset():
    global _keypair, _public_key_string
    _keypair = None
    _public_key_string = None

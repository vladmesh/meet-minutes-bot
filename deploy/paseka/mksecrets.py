#!/usr/bin/env python3
"""ExecStartPre for a Paseka host: write LIVE/.env and LIVE/secrets/google-token.json (0600) from the
Paseka stash, so rotated values are picked up before every run. Prints no secret values.

    python -I deploy/paseka/mksecrets.py --live DIR [--stash DIR] [--telegram-token-file FILE]

The stash is ``secrets.json`` (records name/nonce/ct, AES-GCM, AAD ``paseka-stash v1\\0<name>``) plus ``key``.
The Telegram token is read from a file because the bot that posts the minutes may differ from the stash one.

CHAT_BOT_TOKEN (the assistant's bot, ``meet-minutes chat``) comes from the stash record --chat-token-name when
it exists. It is left out when it equals the token of --telegram-token-file: Paseka's own Telegram channel
long-polls that token, and a second getUpdates poller would take the owner's updates away from it.
"""
import argparse
import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def stash_reader(stash: Path):
    key = AESGCM((stash / "key").read_bytes())
    recs = {r["name"]: r for r in json.loads((stash / "secrets.json").read_text())["secrets"]}

    def get(name: str) -> str:
        r = recs[name]
        return key.decrypt(b64(r["nonce"]), b64(r["ct"]), b"paseka-stash v1\0" + name.encode()).decode()

    return get


def write(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def main() -> None:
    home = Path.home()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", type=Path, default=Path.cwd(), help="data dir (default: current dir)")
    ap.add_argument("--stash", type=Path, default=home / ".local/state/paseka/telegram/stash")
    ap.add_argument("--telegram-token-file", type=Path, default=home / ".config/paseka/telegram.token")
    ap.add_argument("--stt-key-name", default="GROQ_API_KEY")
    ap.add_argument("--oauth-client-name", default="GOOGLE_OAUTH_CLIENT")
    ap.add_argument("--oauth-token-name", default="GOOGLE_OAUTH_TOKEN")
    ap.add_argument("--chat-token-name", default="MASTERMIND_BOT_TOKEN")
    a = ap.parse_args()
    get = stash_reader(a.stash)
    tg = a.telegram_token_file.read_text().strip()
    env = f"STT_API_KEY={get(a.stt_key_name)}\nTELEGRAM_BOT_TOKEN={tg}\n"
    try:
        chat = get(a.chat_token_name).strip()
    except KeyError:
        chat = ""
        print(f"mksecrets: no {a.chat_token_name} in the stash, CHAT_BOT_TOKEN not written")
    if chat and chat == tg:
        print(f"mksecrets: {a.chat_token_name} is the Paseka channel's own token, CHAT_BOT_TOKEN not written")
    elif chat:
        env += f"CHAT_BOT_TOKEN={chat}\n"
    write(a.live / ".env", env)
    client = json.loads(get(a.oauth_client_name))
    client = client.get("web") or client.get("installed") or client
    tok = json.loads(get(a.oauth_token_name))
    (a.live / "secrets").mkdir(mode=0o700, exist_ok=True)
    write(a.live / "secrets/google-token.json", json.dumps({
        "type": "authorized_user", "client_id": client["client_id"], "client_secret": client["client_secret"],
        "refresh_token": tok["refresh_token"], "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": tok["scope"].split()}))
    print("mksecrets: .env and secrets/google-token.json written")


if __name__ == "__main__":
    main()

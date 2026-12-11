#!/bin/sh
# Seal a state snapshot before it goes to a branch anyone can read.
#
#   TG_STATE_KEY=... sh scripts/telegram_state_crypto.sh seal <dir> <out.tar.gz.enc>
#   TG_STATE_KEY=... sh scripts/telegram_state_crypto.sh open <out.tar.gz.enc> <dir>
#
# Why this exists: the workflow runs in a public repository, and the room's state holds
# the owner's own messages and the agents' answers. A branch is a fine place to keep that
# state only if what lands there is ciphertext.
#
# How: tar+gzip, then AES-256-CBC with PBKDF2 (300k iterations, random salt), then
# encrypt-then-MAC - a separate HMAC-SHA256 over the ciphertext, verified before anything
# is decrypted. openssl's `enc` has no AEAD mode, so the MAC is what makes a truncated or
# edited file fail instead of decrypting into garbage.
#
# The key is read from the environment (TG_STATE_KEY), never from argv, so it does not
# appear in `ps`. A missing or too-short key is a hard failure: a snapshot is never
# written in plaintext by accident.
set -eu

CMD=${1:-}
KEY=${TG_STATE_KEY:-}

die() { echo "error: $*" >&2; exit 2; }

[ -n "$CMD" ] || die "usage: $0 seal <dir> <out> | open <in> <dir>"
if [ -z "$KEY" ]; then
  die "TG_STATE_KEY is not set: refusing to touch a state snapshot without a key"
fi
if [ ${#KEY} -lt 32 ]; then
  die "TG_STATE_KEY is shorter than 32 characters: generate one with 'openssl rand -base64 32'"
fi
command -v openssl >/dev/null 2>&1 || die "openssl is required"

case "$CMD" in
  seal)
    DIR=${2:?seal needs a directory}
    OUT=${3:?seal needs an output file}
    [ -d "$DIR" ] || die "no such directory: $DIR"
    # never seal a live lock, a token or a log of a token
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT INT TERM
    tar czf "$tmp/state.tar.gz" -C "$DIR" \
        --exclude='*.lock' --exclude='*.token' --exclude='*.tmp-*' \
        --exclude='room.log' --exclude='telegram.log' --exclude='service.log' .
    openssl enc -aes-256-cbc -pbkdf2 -iter 300000 -salt \
        -pass env:TG_STATE_KEY -in "$tmp/state.tar.gz" -out "$OUT"
    openssl dgst -sha256 -hmac "$KEY" -binary "$OUT" | openssl base64 -A > "$OUT.hmac"
    echo "sealed $(wc -c < "$OUT" | tr -d ' ') bytes to $OUT"
    ;;
  open)
    IN=${2:?open needs an input file}
    DIR=${3:?open needs a destination directory}
    [ -f "$IN" ] || die "no such file: $IN"
    [ -f "$IN.hmac" ] || die "no $IN.hmac: an unverified snapshot is not decrypted"
    want=$(openssl dgst -sha256 -hmac "$KEY" -binary "$IN" | openssl base64 -A)
    got=$(cat "$IN.hmac")
    if [ "$want" != "$got" ]; then
      die "the snapshot failed its MAC: wrong key, or the file was changed"
    fi
    mkdir -p "$DIR"
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT INT TERM
    openssl enc -d -aes-256-cbc -pbkdf2 -iter 300000 \
        -pass env:TG_STATE_KEY -in "$IN" -out "$tmp/state.tar.gz"
    tar xzf "$tmp/state.tar.gz" -C "$DIR"
    echo "opened $(wc -c < "$IN" | tr -d ' ') bytes into $DIR"
    ;;
  *)
    die "unknown command: $CMD (use seal or open)"
    ;;
esac

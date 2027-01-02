#!/bin/sh
set -eu
umask 077

: "${TPM2_PKCS11_STORE:?Set TPM2_PKCS11_STORE}"
: "${P11_USER_PIN:?Set P11_USER_PIN}"
: "${P11_SO_PIN:?Set P11_SO_PIN}"
: "${SEAL_CONFIG_DIR:?Set SEAL_CONFIG_DIR}"
: "${OPENBAO_DATA_PATH:?Set OPENBAO_DATA_PATH to the configured PebbleDB directory}"

module=/opt/tpm2-pkcs11/libtpm2_pkcs11.so
token=OpenBao
key=bao-root
marker="$TPM2_PKCS11_STORE/.openbao-seal"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
printf 'OpenBao TPM OAEP verification' > "$tmp/plain"

p11() { pkcs11-tool --module "$module" "$@"; }

# A subshell prevents a failed candidate from changing the selected hash.
probe_hash() (
    hash="$1"
    : > "$tmp/encrypt.log"
    : > "$tmp/decrypt.log"
    p11 --token-label "$token" --label "$key" --pin env:P11_USER_PIN \
        --encrypt --mechanism RSA-PKCS-OAEP --hash-algorithm "SHA$hash" \
        --mgf "MGF1-SHA$hash" --input-file "$tmp/plain" --output-file "$tmp/cipher" \
        >"$tmp/encrypt.log" 2>&1 || return 1
    p11 --token-label "$token" --label "$key" --pin env:P11_USER_PIN \
        --decrypt --mechanism RSA-PKCS-OAEP --hash-algorithm "SHA$hash" \
        --mgf "MGF1-SHA$hash" --input-file "$tmp/cipher" --output-file "$tmp/result" \
        >"$tmp/decrypt.log" 2>&1 || return 1
    cmp -s "$tmp/plain" "$tmp/result"
)

if [ -e "$marker" ]; then
    # Do not source writable PVC contents as shell code.
    IFS=' ' read -r stored_token stored_key bits hash < "$marker"
    [ "$stored_token" = "$token" ] && [ "$stored_key" = "$key" ] || {
        echo "Stored token or key label differs from configuration" >&2
        exit 1
    }
    case "$bits:$hash" in
        2048:256|2048:384|2048:512|3072:256|3072:384|3072:512|4096:256|4096:384|4096:512) ;;
        *) echo "Invalid stored seal parameters" >&2; exit 1 ;;
    esac
    probe_hash "$hash" || {
        echo "Existing seal key failed verification; refusing to replace it" >&2
        cat "$tmp/encrypt.log" "$tmp/decrypt.log" >&2
        exit 1
    }
else
    # A missing marker with existing data or a non-empty store may indicate
    # interrupted initialization or lost metadata. Never reset either.
    if [ -e "$OPENBAO_DATA_PATH" ]; then
        echo "OpenBao data exists without a seal marker; refusing to create a replacement key" >&2
        exit 1
    fi
    if [ ! -e "$TPM2_PKCS11_STORE" ] && ! mkdir "$TPM2_PKCS11_STORE"; then
        echo "Cannot create the TPM store; manual investigation required" >&2
        exit 1
    fi
    if [ ! -d "$TPM2_PKCS11_STORE" ] || [ -L "$TPM2_PKCS11_STORE" ]; then
        echo "TPM store is not a directory or is a symlink; manual investigation required" >&2
        exit 1
    fi
    entries="$(find "$TPM2_PKCS11_STORE" -mindepth 1 -maxdepth 1 -print -quit)" || {
        echo "Cannot inspect TPM store; manual investigation required" >&2
        exit 1
    }
    if [ -n "$entries" ]; then
        echo "Store is not empty and has no completed seal marker; manual recovery required" >&2
        find "$TPM2_PKCS11_STORE" -mindepth 1 -maxdepth 1 -print >&2
        exit 1
    fi
    # Prevent concurrent initializers from both acting on an empty directory.
    # Leave the lock behind on failure so a partial initialization fails closed.
    init_lock="$TPM2_PKCS11_STORE/.openbao-init-lock"
    if ! mkdir "$init_lock"; then
        echo "Cannot acquire TPM store initialization lock; manual investigation required" >&2
        exit 1
    fi
    entries="$(find "$TPM2_PKCS11_STORE" -mindepth 1 -maxdepth 1 ! -name .openbao-init-lock -print -quit)" || {
        echo "Cannot inspect locked TPM store; manual investigation required" >&2
        exit 1
    }
    if [ -n "$entries" ]; then
        echo "Store changed during initialization; manual recovery required" >&2
        exit 1
    fi

    p11 --slot-index 0 --init-token --label "$token" --so-pin env:P11_SO_PIN
    p11 --token-label "$token" --init-pin --login --so-pin env:P11_SO_PIN --pin env:P11_USER_PIN
    p11 --token-label "$token" --list-mechanisms > "$tmp/mechanisms"
    grep -q '^  RSA-PKCS-OAEP,' "$tmp/mechanisms" || {
        echo "RSA-OAEP is not supported" >&2
        exit 1
    }
    bits="$(sed -n 's/^  RSA-PKCS-KEY-PAIR-GEN, keySize={[0-9]*,\([0-9]*\)}.*/\1/p' "$tmp/mechanisms")"
    case "$bits" in
        2048|3072|4096) ;;
        *) echo "Unsupported or insufficient RSA key size: $bits" >&2; exit 1 ;;
    esac
    p11 --token-label "$token" --pin env:P11_USER_PIN --label "$key" \
        --keypairgen --key-type "rsa:$bits" --usage-decrypt

    # Establish a baseline; never treat authentication or general TPM errors
    # as a reason to downgrade.
    probe_hash 256 || {
        echo "RSA-OAEP/SHA-256 verification failed" >&2
        cat "$tmp/encrypt.log" "$tmp/decrypt.log" >&2
        exit 1
    }
    hash=256
    for candidate in 512 384; do
        if probe_hash "$candidate"; then
            hash="$candidate"
            break
        fi
        if ! grep -Eiq 'CKR_MECHANISM_(PARAM_)?INVALID|TPM2_RC_(HASH|SCHEME)|hash algorithm.*(unsupported|not supported)' "$tmp/encrypt.log" "$tmp/decrypt.log"; then
            echo "Could not safely determine OAEP/SHA-$candidate support" >&2
            cat "$tmp/encrypt.log" "$tmp/decrypt.log" >&2
            exit 1
        fi
    done
    printf '%s %s %s %s\n' "$token" "$key" "$bits" "$hash" > "$marker.tmp"
    mv "$marker.tmp" "$marker"
    rmdir "$init_lock"
fi

mkdir -p "$SEAL_CONFIG_DIR"
cat > "$SEAL_CONFIG_DIR/seal.hcl.tmp" <<EOF
seal "pkcs11" {
  lib = "$module"
  token_label = "$token"
  key_label = "$key"
  mechanism = "CKM_RSA_PKCS_OAEP"
  rsa_oaep_hash = "sha$hash"
}
EOF
mv "$SEAL_CONFIG_DIR/seal.hcl.tmp" "$SEAL_CONFIG_DIR/seal.hcl"
echo "Verified RSA-$bits OAEP/SHA-$hash seal key"

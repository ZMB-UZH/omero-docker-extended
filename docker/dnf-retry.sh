#!/usr/bin/env bash
# Inputs: a DNF transaction and its arguments. Output: successful update or
# install, or a nonzero exit after bounded retries. Build containers only.
set -euo pipefail

attempts="${DNF_MAX_ATTEMPTS:-3}"
delay="${DNF_RETRY_SLEEP_SECONDS:-0}"
fallback="${DNF_USE_ROCKY_MIRRORLIST:-1}"
if [[ "$attempts" != [1-9] && "$attempts" != [1-9][0-9] ]] ||
    [[ "$delay" == *[!0-9]* || ${#delay} -gt 4 || "$fallback" != [01] ]]; then
    echo "Invalid DNF retry settings." >&2
    exit 2
fi

# Replace Rocky mirrors only when paired with their advertised download location.
# Keep DNF variables in the repo file: --setopt=baseurl does not expand them.
# Inputs: repository and temporary directories. Output: private direct-download files.
direct_repositories() {
    local source="$1" target="$2" file
    for file in "$source"/*.repo; do
        [[ -f "$file" ]] || continue
        case "${file##*/}" in
            rocky*.repo)
                awk '
                    /^mirrorlist=https:\/\/mirrors\.rockylinux\.org\// { mirror=$0; next }
                    mirror && /^#baseurl=https?:\/\/dl\.rockylinux\.org\// {
                        sub(/^#baseurl=https?:/, "baseurl=https:")
                        mirror=""
                    }
                    mirror && /^\[/ { print mirror; mirror="" }
                    { print }
                    END { if (mirror) print mirror }
                ' "$file" > "$target/${file##*/}"
                ;;
            *) cp -- "$file" "$target/" ;;
        esac
    done
}

# These applications use binary RPMs, never debug symbols or source packages.
opts=(-y --refresh --setopt=timeout=20 --setopt=retries=2
      --setopt=install_weak_deps=False --disablerepo='*-source' --disablerepo='*-debuginfo')
for ((attempt=1; attempt<=attempts; attempt++)); do
    if dnf "${opts[@]}" "$@"; then
        exit 0
    fi
    if (( attempt == attempts )); then
        echo "DNF failed after $attempt attempts." >&2
        exit 1
    fi
    if (( attempt == 1 && fallback == 1 )); then
        repos="$(mktemp -d)"
        trap 'rm -rf -- "$repos"' EXIT
        direct_repositories /etc/yum.repos.d "$repos"
        opts+=("--setopt=reposdir=$repos")
        dnf clean metadata
    fi
    echo "DNF attempt $attempt failed. Retrying in ${delay}s." >&2
    sleep "$delay"
done

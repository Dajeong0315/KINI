#!/bin/bash
# Run from a RunPod startup command after the persistent disk is mounted.
set -euo pipefail
umask 077
base=/workspace/kini-runpod
release="$base/current"
export TZ=Etc/UTC
export PATH="$base/ollama/bin:$base/tailscale:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin"
speech_library_path="$base/venv/lib/python3.12/site-packages/nvidia/cublas/lib:$base/venv/lib/python3.12/site-packages/nvidia/cudnn/lib:/usr/local/lib/python3.12/dist-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/dist-packages/nvidia/cudnn/lib:${LD_LIBRARY_PATH:-}"

mkdir -p "$base/logs" /run/tailscale
chmod 700 "$base/logs"
exec 9>/run/kini-production-boot.lock
flock -n 9 || exit 0

for spec in "kini-check:1901:home" "kini-reminders:1902:reminders-home" "kini-retention:1903:retention-home"; do
    IFS=: read -r user uid home <<< "$spec"
    if ! id "$user" >/dev/null 2>&1; then
        useradd --uid "$uid" --user-group --home-dir "$base/$home" --create-home --shell /bin/bash "$user"
    fi
    test "$(id -u "$user")" = "$uid"
done

if [ ! -e /usr/local/lib/ollama ]; then
    ln -s "$base/ollama/lib/ollama" /usr/local/lib/ollama
fi
ln -sf /usr/share/zoneinfo/Etc/UTC /etc/localtime
echo Etc/UTC > /etc/timezone

# The operator arms this root-owned file only when the AWS jobs are drained.
if [ -f "$base/enable-cron" ]; then
    if [ ! -x /usr/sbin/cron ]; then
        DEBIAN_FRONTEND=noninteractive apt-get update -qq 9>&-
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq cron 9>&-
    fi
    install -o root -g root -m 0644 "$base/kini-production.cron" /etc/cron.d/kini-production
else
    rm -f /etc/cron.d/kini-production
fi

start_ollama() {
    local port=$1
    OLLAMA_NO_CLOUD=1 OLLAMA_HOST="127.0.0.1:$port" OLLAMA_MODELS="$base/models/ollama" \
        ollama serve >>"$base/logs/ollama-$port.log" 2>&1 9>&- &
    ollama_pids[$port]=$!
}

cd "$release"
declare -A ollama_pids
web_pid=
while true; do
    if [ -f "$base/enable-cron" ] && ! pgrep -x cron >/dev/null; then /usr/sbin/cron 9>&-; fi
    for port in 11434 11435; do
        pid=${ollama_pids[$port]:-}
        if { [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; } &&
                ! curl -fsS --max-time 3 "http://127.0.0.1:$port/api/version" >/dev/null 2>&1; then
            start_ollama "$port"
        fi
    done
    if ! pgrep -x tailscaled >/dev/null; then
        mkdir -p "$base/tailscale-state"
        chmod 700 "$base/tailscale-state"
        tailscaled --tun=userspace-networking --statedir="$base/tailscale-state" \
            --state="$base/tailscale-state/tailscaled.state" \
            --socket=/run/tailscale/tailscaled.sock >>"$base/logs/tailscale.log" 2>&1 9>&- &
    fi
    if [ ! -f "$base/web-paused" ] && { [ -z "$web_pid" ] || ! kill -0 "$web_pid" 2>/dev/null; }; then
        if curl -fsS --max-time 3 http://127.0.0.1:11434/api/version >/dev/null 2>&1 &&
                curl -fsS --max-time 3 http://127.0.0.1:11435/api/version >/dev/null 2>&1; then
            runuser -u kini-check -- env LD_LIBRARY_PATH="$speech_library_path" "$base/venv/bin/python" \
                deploy/api/runpod_full.py start --env "$base/private/runpod.env" \
                >>"$base/logs/web.log" 2>&1 9>&- &
            web_pid=$!
        fi
    fi
    sleep 8 9>&-
done

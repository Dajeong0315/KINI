#!/bin/sh
# Run as root from a reviewed release directory. No migration/data import here.
set -eu
test "$(id -u)" = 0
test -f deploy/api/requirements.lock.txt
test -f .env.example
getent passwd kini-b >/dev/null || useradd --system --home /var/lib/kini-b --shell /usr/sbin/nologin kini-b
install -d -m 0755 /opt/kini-b /etc/kini-b
install -o root -g kini-b -m 0640 deploy/api/meal-feedback-options.v1.json /etc/kini-b/meal-feedback-options.v1.json
install -d -o kini-b -g kini-b -m 0700 /var/lib/kini-b
python3 -m venv /opt/kini-b/venv
/opt/kini-b/venv/bin/pip install -r deploy/api/requirements.lock.txt
install -o root -g root -m 0644 deploy/api/kini-b.service /etc/systemd/system/kini-b.service
if ! test -f /etc/kini-b/runtime.env; then
    install -o root -g kini-b -m 0640 .env.example /etc/kini-b/runtime.env
    sed -i \
        -e 's|^KINI_DB_PATH=.*|KINI_DB_PATH=/var/lib/kini-b/synthetic.sqlite3|' \
        -e 's|^KINI_MEAL_FEEDBACK_OPTIONS_FILE=.*|KINI_MEAL_FEEDBACK_OPTIONS_FILE=/etc/kini-b/meal-feedback-options.v1.json|' \
        /etc/kini-b/runtime.env
fi
systemctl daemon-reload
printf '%s\n' 'Installed. Prepare synthetic store and current symlink before starting kini-b.'

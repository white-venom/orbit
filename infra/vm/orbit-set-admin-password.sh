#!/bin/bash
# Set a dashboard user's password in the live Orbit database (run by infra/host/Set-OrbitAdminPassword.ps1).
# stdin line 1: sudo password (base64), line 2: new dashboard password (base64). $1 = username (default admin).
# Uses the backend's own hashing (argon2), clears must_change_password and logs the user out everywhere.
set -euo pipefail
USERNAME="${1:-admin}"
IFS= read -r L1; IFS= read -r L2
PW="$(printf %s "$L1" | tr -cd 'A-Za-z0-9+/=' | base64 -d)"
NEWB64="$(printf %s "$L2" | tr -cd 'A-Za-z0-9+/=')"
unset L1 L2
# The Python code goes into the container as a file: a heredoc on the sudo command would replace the
# stdin that carries the sudo password.
PYF="$(mktemp --suffix=.py)"
cat > "$PYF" <<'PY'
import base64, os, sys

sys.path.insert(0, os.getcwd())  # the container's working directory holds the backend's app package
from sqlalchemy import create_engine, text
from app.security import hash_password

new = base64.b64decode(sys.argv[1]).decode()
if len(new) < 10:
    sys.exit("The password must be at least 10 characters.")
engine = create_engine(os.environ["ORBIT_DATABASE_URL"])
with engine.begin() as c:
    n = c.execute(
        text(
            "UPDATE users SET password_hash = :h, must_change_password = false, "
            "session_version = session_version + 1 WHERE username = :u"
        ),
        {"h": hash_password(new), "u": os.environ["ORBIT_USER"]},
    ).rowcount
print(f"updated {n} user(s)")
sys.exit(0 if n == 1 else 1)
PY
chmod 644 "$PYF"
printf "%s\n" "$PW" | sudo -S -p "" docker cp "$PYF" orbit-orbit-backend-1:/tmp/orbit-set-pw.py
rm -f "$PYF"
rc=0
printf "%s\n" "$PW" | sudo -S -p "" docker exec -e ORBIT_USER="$USERNAME" orbit-orbit-backend-1 python /tmp/orbit-set-pw.py "$NEWB64" || rc=$?
printf "%s\n" "$PW" | sudo -S -p "" docker exec -u 0 orbit-orbit-backend-1 rm -f /tmp/orbit-set-pw.py || true
unset PW NEWB64
exit $rc

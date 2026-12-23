#!/bin/bash
# Build a small shop project, break it the way real projects break, and ask wy why.
# Runs in a temporary folder and needs no internet access.
set -e
here="$(cd "$(dirname "$0")" && pwd)"
wy="$here/../bin/wy"
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
mkdir "$work/shop" "$work/wheels"; cd "$work/shop"
step() { printf '\n\033[1m### %s\033[0m\n' "$*"; }
wheel() { python3 "$here/make_wheel.py" "$work/wheels" "$@"; }
pip_install() { venv/bin/pip install -q --disable-pip-version-check --no-index --find-links "$work/wheels" "$@"; }

wheel pricelib 1.4.0 'def add_tax(amount, rate): return round(amount * (1 + rate), 2)
'
wheel pricelib 2.0.0 'def add_tax(amount, *, percent): return round(amount * (1 + percent / 100), 2)
'
wheel colorlib 0.1.0 ''
wheel colorlib 0.2.0 ''

cat > shop.py <<'PY'
import json, os
from pricelib import add_tax

config = json.load(open("config.json"))
total = add_tax(config["price"], config["tax"])
print(os.environ.get("SHOP_CURRENCY", "INR"), total)
assert total == 118.0, f"expected 118.0, got {total}"
PY
echo '{"price": 100, "tax": 0.18}' > config.json
printf 'venv/\n.wy/\n__pycache__/\n' > .gitignore
git init -q . && git add . && git -c user.name=demo -c user.email=demo@example.com commit -qm "Shop"
python3 -m venv venv
pip_install pricelib==1.4.0 colorlib==0.1.0

step "Last night: it works"
"$wy" run venv/bin/python shop.py

step "This morning: someone upgraded packages. git diff shows:"
pip_install pricelib==2.0.0 colorlib==0.2.0
export EDITOR_THEME=dark
git status --short; git diff --stat; echo "(nothing)"

step "wy explains it"
"$wy" run venv/bin/python shop.py || true

step "wy proves it"
"$wy" prove

step "Go back to 1.4.0, then change the config instead"
pip_install pricelib==1.4.0
"$wy" run venv/bin/python shop.py
echo '{"price": 100, "tax": 0.28}' > config.json
"$wy" run venv/bin/python shop.py || true

step "What wy recorded"
"$wy" log; echo; "$wy" show

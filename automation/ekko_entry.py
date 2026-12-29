"""Install this file in HERMES_HOME/scripts and point the Ekko job's workdir at the checkout."""
from pathlib import Path
import json, subprocess, sys, os, datetime
root=Path.cwd().resolve()
state=root.parent/'state'
if not (root/'upstream.json').is_file() or not state.is_dir():
    raise SystemExit('Expected the private Windows port repository as working directory')
if (state/'replay.json').is_file():
    print((state/'replay.json').read_text(encoding='utf-8-sig'))
else:
    proc=subprocess.run([sys.executable,'-X','utf8','automation/maintain.py','tick'],
        cwd=root, capture_output=True,encoding='utf-8',timeout=600)
    if proc.returncode:
        (state/'last-error.log').write_text(datetime.datetime.now().isoformat()+'\n'+proc.stderr[-3000:],encoding='utf8')
        raise SystemExit('Local updater failed. Check state/last-error.log before retrying.')
    print(proc.stdout.strip())

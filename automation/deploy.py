"""Deploy only the Windows allowlist. Keep the runner, user data and virtualenv separate."""
import hashlib, json, os, subprocess, sys, tempfile, shutil, re
from pathlib import Path
from contextlib import contextmanager
import win32file,win32con
ROOT=Path(__file__).resolve().parents[1]
FILES=("README.md","SKILL.md","LICENSE","build.cmd","win.ps1","requirements.txt",
       "scripts/win.py","scripts/cdp.js","references/控制面详解.md","references/取证规范.md",
       "references/权限与故障.md","references/踩坑实录.md")
PRESERVE=("references/app档案.md","references/windows-apps.json")
def must(check,msg):
    if not check: raise ValueError(msg)

def write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".huashu-")
    try:
        with os.fdopen(fd,"wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)

def dump(path,obj):
    write(path,(json.dumps(obj,ensure_ascii=False,indent=2)+"\n").encode())
def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def run(args,cwd=ROOT,timeout=90,env=None):
    res=subprocess.run([str(x) for x in args],cwd=cwd,timeout=timeout,env={**os.environ,
        'GIT_TERMINAL_PROMPT':'0','GH_PROMPT_DISABLED':'1','PYTHONUTF8':'1','PYTHONDONTWRITEBYTECODE':'1',**(env or {})},
        capture_output=True,encoding='utf-8',errors='replace')
    if res.returncode: raise RuntimeError(str(args[0])+" failed: "+(res.stderr or res.stdout)[-1300:])
    return res.stdout.strip()

def digest(root):
    result={}
    for name in FILES:
        p=root/name
        must(p.resolve()==root.resolve()/name and not p.is_symlink(),"link "+name)
        result[name]=hashlib.sha256(p.read_bytes().replace(b"\r\n",b"\n")).hexdigest()
    return result

@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    h=win32file.CreateFile(str(path),win32con.GENERIC_READ|win32con.GENERIC_WRITE,0,None,
                          win32con.OPEN_ALWAYS,win32con.FILE_ATTRIBUTE_NORMAL,None)
    try: yield
    finally: h.Close()

def static(root):
    code=(root/'scripts/win.py').read_text(encoding="utf8")
    compile(code,"win.py","exec")
    run(["node","--check",root/"scripts/cdp.js"])
    body=(root/"SKILL.md").read_text(encoding="utf8")
    must(body.startswith("---\nname: huashu-win-use\n"),"skill name changed")
    for path in re.findall(r"\]\(([^():]+)\)",body):
        must((root/path).is_file() and (root/path).resolve().is_relative_to(root.resolve()),"bad link "+path)
    must(all((root/f).is_file() for f in FILES+PRESERVE),"incomplete package")

def smoke(root):
    static(root)
    out=run([sys.executable,root/'scripts/win.py','--help'],timeout=15)
    must(all("win "+c in out for c in ("probe","snapshot","ref","see","op","key","shot")),"missing commands")

def verify(root,state):
    smoke(root)
    res=subprocess.run([sys.executable,str(ROOT/'tests/test_port.py')],cwd=ROOT,
        env={**os.environ,"PORT_TEST_ROOT":str(root),"PYTHONUTF8":"1","PYTHONDONTWRITEBYTECODE":"1"},
        stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding="utf8",timeout=200)
    write(state/"test-last.log",res.stdout.encode())
    must(res.returncode==0 and re.search(r"Ran (?:1[3-9]|[2-9]\d|\d{3,}) tests",res.stdout),"native tests failed")
    # Also exercise new approved regression cases, without replacing the baseline suite.
    if (root/'tests/test_port.py').read_bytes().replace(b"\r\n",b"\n") != (ROOT/'tests/test_port.py').read_bytes().replace(b"\r\n",b"\n"):
        run([sys.executable,root/'tests/test_port.py'],timeout=200,env={"PORT_TEST_ROOT":str(root)})
    run([sys.executable,ROOT/'tests/test_update.py'],timeout=80)
    # The validator, when present, is from the trusted local workspace.
    checker=Path(read(state/'config.json')['skill']).parent/'oil-skill-creator/scripts/validate_skill.py'
    if checker.is_file():
        run([sys.executable,checker,root,"--public","--strict","--weak-model","--universal"])

def manifest(root,sha):
    return dict(commit=sha,hashes=digest(root))

def restore(live,state):
    tx=read(state/'transaction.json')
    backup=state/'backups'/tx['old']['commit']
    must(digest(backup)==tx['old']['hashes'],"backup changed")
    actual=digest(live)
    for name in FILES:
        must(actual[name] in (tx['old']['hashes'][name],tx['new']['hashes'][name]),"external edit during recovery")
    for name in FILES:
        if actual[name]!=tx['old']['hashes'][name]:
            write(live/name,(backup/name).read_bytes())
    must(digest(live)==tx['old']['hashes'],"rollback failed")
    dump(state/'installed.json',tx['old'])
    dump(state/'rejected.json',{"commit":tx["new"]["commit"]})
    (state/'transaction.json').unlink()

def install(src,live,state,sha,check=smoke):
    must(re.fullmatch('[0-9a-f]{40}',sha),"invalid revision")
    old=read(state/'installed.json')
    must(digest(live)==old['hashes'],"local changes detected, merge first")
    if old['commit']==sha:
        must(digest(src)==old["hashes"],"revision content changed")
        return 'current'
    if (state/'rejected.json').exists():
        must(read(state/'rejected.json')['commit']!=sha,"quarantined candidate")
    new=manifest(src,sha)
    bak=state/'backups'/old['commit']
    for name in FILES:
        write(bak/name,(live/name).read_bytes())
    must(digest(bak)==old['hashes'],"cannot verify backup")
    dump(state/'transaction.json',{"old":old,"new":new})
    try:
        for name in FILES:
            if new['hashes'][name]!=old['hashes'][name]:
                write(live/name,(src/name).read_bytes())
        must(digest(live)==new['hashes'],"post-copy mismatch")
        check(live)
        dump(state/'installed.json',new)
        (state/'transaction.json').unlink()
        return 'installed'
    except BaseException:
        restore(live,state)
        raise

"""Ekko preflight: reconcile trusted main, prepare a port, consume an isolated model response."""
import ast, datetime, re, sys, tempfile, os, time, json, hashlib, subprocess
from pathlib import Path
from deploy import (ROOT,FILES,PRESERVE,must,read,write,dump,run,digest,manifest,exclusive,
                    static,verify,install,restore,smoke)
STATE=ROOT.parent/'state'
MAC=STATE/'upstream.git'
OWNER="jigongxian900-dotcom/huashu-win-use"
URL="https://github.com/"+OWNER+".git"
SOURCE="https://github.com/alchaincyf/huashu-mac-use.git"
ALLOWED=("scripts/win.py","scripts/cdp.js","SKILL.md","README.md","tests/test_port.py")
def git(*args,repo=ROOT,env=None):
    return run(['git','-c','core.quotepath=false',*args],cwd=repo,env=env)
def gh(*args):
    return run(['gh',*args])
def record(status,**extra):
    data=dict(at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"),status=status,**extra)
    dump(STATE/'status.json',data)
    with (STATE/'history.jsonl').open("a",encoding="utf8") as out:
        out.write(json.dumps(data,ensure_ascii=False)+"\n")
def valid(sha):
    must(isinstance(sha,str) and re.fullmatch(r"[0-9a-f]{40}",sha),"invalid commit")
    return sha

def show(sha,name,repo=ROOT):
    return subprocess.check_output(["git","show",valid(sha)+":"+name],cwd=repo,timeout=20)

def materialize(sha,dst):
    for name in FILES+PRESERVE+("upstream.json","tests/test_port.py","tests/target.py"):
        data=show(sha,name)
        must(len(data)<1_500_000,"oversized file "+name)
        write(dst/name,data)
    return dst

def reconcile(sha,cfg,bootstrap=False):
    live=Path(cfg["skill"])
    must(live.name=="huashu-win-use" and not live.is_symlink() and live.resolve()==live.absolute(),"unexpected target")
    lock=Path(os.environ["LOCALAPPDATA"])/'huashu-win-use/deploy.lock'
    with exclusive(lock):
        if (STATE/'transaction.json').exists():
            restore(live,STATE)
    marker=STATE/'installed.json'
    if marker.exists():
        old=read(marker)
        must(digest(live)==old["hashes"],"local changes detected; preserved")
        if sha==old["commit"]: return 'current'
        git("merge-base","--is-ancestor",valid(old["commit"]),sha)
        if (STATE/'rejected.json').exists():
            must(read(STATE/'rejected.json')["commit"]!=sha,"candidate quarantined")
    else:
        must(bootstrap,"no verified installation record")
    with tempfile.TemporaryDirectory(dir=STATE) as d:
        package=materialize(sha,Path(d)/"huashu-win-use")
        if not marker.exists():
            must(digest(live)==digest(package),"initial content mismatch")
        try:
            verify(package,STATE)
        except Exception:
            dump(STATE/'rejected.json',dict(commit=sha,reason='preinstall verification failed'))
            raise
        with exclusive(lock):
            if not marker.exists():
                must(digest(live)==digest(package),"initial files changed")
                dump(marker,manifest(live,sha))
                return 'initialized'
            return install(package,live,STATE,sha)

def track():
    if not MAC.exists():
        git("init","--bare",str(MAC))
    git("fetch","--no-tags",SOURCE,"+HEAD:refs/heads/watch","+refs/tags/v*:refs/tags/v*",repo=MAC)
    head=valid(git("rev-parse","refs/heads/watch",repo=MAC))
    tags=git("tag","--sort=-v:refname",repo=MAC).splitlines()
    tag=next(x for x in tags if re.fullmatch(r"v\d+\.\d+\.\d+",x))
    return dict(head=head,tag=tag,tag_commit=valid(git("rev-parse",tag+"^{commit}",repo=MAC)))

def diff_files(old,new):
    return git("diff","--name-only",valid(old),valid(new),"--",repo=MAC).splitlines()

def display_only(files):
    return bool(files) and all(x in ("README.md","references/about-author.md") or x.startswith("assets/") for x in files)

def packet(sha,prev,fresh,files,ticket):
    text=git('diff','--no-ext-diff','--no-textconv','-U3',prev['head'],fresh['head'],'--',
             'scripts','SKILL.md','references',repo=MAC)
    # Keep useful Windows equivalents near each upstream hunk. Untrusted text is data only.
    code=show(sha,"scripts/win.py").decode()
    names=set(re.findall(r'\b[a-z]{3,}\b',text.lower()))
    funcs=[]
    for node in ast.parse(code).body:
        if isinstance(node,ast.FunctionDef):
            score=sum(len(x) for x in node.name.split('_') if x in names)
            if score: funcs.append((score,node))
    selected=[]
    for _,node in sorted(funcs,key=lambda item:-item[0])[:10]:
        selected.append(ast.get_source_segment(code,node))
    if not selected: selected=[code[:3200]]
    windows={"scripts/win.py":"\n\n".join(selected)[:19000],
             "SKILL.md":show(sha,"SKILL.md").decode()[:4500],
             "tests/test_port.py":show(sha,"tests/test_port.py").decode()[:4000]}
    if "scripts/cdp.js" in files:
        windows["scripts/cdp.js"]=show(sha,"scripts/cdp.js").decode()[:14000]
    if any(f.startswith('references/') for f in files):
        windows["README.md"]=show(sha,"README.md").decode()
    return dict(ticket=ticket,files=files[:80],source=fresh,base=sha,diff=text[:18000],
                incomplete=len(text)>18000 or len(files)>80,windows=windows)

def response(folder,ticket):
    for p in sorted(folder.glob("*.md"), reverse=True)[:24]:
        raw=p.read_text(encoding='utf-8-sig',errors='replace')
        msg=raw.partition("\n## Response\n")[2].strip()
        if msg.startswith("```"):
            msg=msg.partition('\n')[2].removesuffix("```").strip()
        try: obj=json.loads(msg)
        except ValueError: continue
        if isinstance(obj,dict) and obj.get('ticket')==ticket:
            return obj
    return None

def apply_edits(pkg,obj):
    must(obj.get('ticket')==pkg['ticket'],"ticket mismatch")
    edits=obj['edits']
    must(isinstance(edits,list) and len(edits)<=24,"invalid edit list")
    out={}
    for e in edits:
        f=e["file"]
        must(f in ALLOWED and f in pkg["windows"],"path denied")
        old,new=e['old'],e['new']
        must(isinstance(old,str) and isinstance(new,str) and old.strip() and len(new)<30000
             and old!=new and old in pkg["windows"][f] and "\0" not in new,"bad replacement")
        if f not in out: out[f]=show(pkg["base"],f).decode()
        must(out[f].count(old)==1,"ambiguous source")
        out[f]=out[f].replace(old,new,1)
    for f,w in out.items():
        if f.endswith('.py'): compile(w,f,'exec')
    return out

def publish(sha,pkg,obj,stage):
    must(sha==pkg["base"],"stale candidate")
    edits=apply_edits(pkg,obj)
    for f,text in edits.items(): write(stage/f,text.encode())
    # Preserve the diff even when the platform needs manual follow-up.
    for f,text in edits.items():
        write(STATE/'queue'/pkg['ticket']/'preview'/(f+'.txt'),text.encode())
    if not edits or pkg['incomplete']:
        record("review_required",ticket=pkg['ticket'],reason="partial or platform-specific",
               summary=str(obj.get('summary',''))[:400])
        return "review_required"
    meta=read(stage/'upstream.json')
    meta.update(pkg['source'])
    dump(stage/'upstream.json',meta)
    p=stage/'SKILL.md'
    body=p.read_text(encoding="utf8")
    old=re.search(r'^  version: "([0-9.]+)"',show(sha,'SKILL.md').decode(),re.M).group(1)
    major,minor,patch=map(int,old.split('.'))
    body=re.sub(r'^  version: ".*"$',f'  version: "{major}.{minor}.{patch+1}"',body,flags=re.M)
    body=re.sub(r'^  upstream_version: ".*"$','  upstream_version: "'+meta['tag'][1:]+'"',body,flags=re.M)
    write(p,body.encode())
    static(stage)
    branch="port/"+pkg["ticket"]
    existing=gh("pr","list","-R",OWNER,"--state","all","--head",branch,"--json","url","--jq",".[0].url // empty")
    if existing: return existing
    ref="refs/heads/"+branch
    remote=git("ls-remote","--heads","origin",ref)
    if not remote:
        env={"GIT_INDEX_FILE":str(stage.parent/'candidate.index')}
        git('read-tree',sha,env=env)
        for name in sorted(set(edits)|{'SKILL.md','upstream.json'}):
            oid=git('hash-object','-w','--no-filters',str(stage/name))
            git('update-index','--add','--cacheinfo','100644',oid,name,env=env)
        tree=git('write-tree',env=env)
        commit=git('commit-tree',tree,'-p',sha,'-m','Port upstream '+meta['head'][:12])
        git("push","origin",commit+":"+ref)
    return gh("pr","create","-R",OWNER,"--head",branch,"--base","main","--draft",
        "--title","Windows port "+meta["tag"]+" "+meta["head"][:10],
        "--body","Ekko DeepSeek candidate. Syntax and package checks passed. Review input, permissions and behavior before merging. Native tests run on approved main before local rollout. Source: https://github.com/alchaincyf/huashu-mac-use/commit/"+meta['head'])

def tick(bootstrap=False):
    cfg=read(STATE/"config.json")
    must(git('remote','get-url','origin')==URL and git('remote','get-url','--push','origin')==URL,"remote changed")
    must(gh('api','repos/'+OWNER,'--jq','.visibility')=='private',"repository not private")
    git('fetch','--no-tags','origin','refs/heads/main:refs/remotes/origin/main')
    sha=valid(git('rev-parse','refs/remotes/origin/main'))
    result=reconcile(sha,cfg,bootstrap)
    prev=json.loads(show(sha,'upstream.json'))
    fresh=track()
    if fresh["tag"]==prev["tag"]:
        must(fresh["tag_commit"]==prev["tag_commit"],"upstream tag moved")
    old=valid(prev['head'])
    git("merge-base","--is-ancestor",old,fresh["head"],repo=MAC)
    files=diff_files(old,fresh["head"])
    details=dict(windows=sha,installation=result,upstream=fresh,files=files[:80])
    if old==fresh["head"] and fresh["tag"]==prev["tag"]:
        record("current",**details)
        return
    if display_only(files) and fresh["tag"]==prev["tag"]:
        record("presentation_only",**details)
        return
    ticket=hashlib.sha256((sha+fresh['head']+fresh['tag']+fresh['tag_commit']).encode()).hexdigest()[:20]
    folder=STATE/'queue'/ticket
    folder.mkdir(parents=True,exist_ok=True)
    done=folder/'result.json'
    if done.exists():
        record("pending_review",ticket=ticket,**read(done),**details)
        return
    req=folder/'request.json'
    if not req.exists(): dump(req,packet(sha,prev,fresh,files,ticket))
    pkg=read(req)
    must(pkg['source']==fresh and pkg['base']==sha,"stale upstream")
    answer=response(Path(cfg['home'])/'cron/output'/cfg['job'],ticket)
    if answer:
        dump(folder/'answer.json',answer)
        with tempfile.TemporaryDirectory(dir=STATE) as td:
            stage=materialize(sha,Path(td)/'huashu-win-use')
            try: url=publish(sha,pkg,answer,stage)
            except (ValueError,SyntaxError,KeyError,TypeError) as exc:
                dump(done,{"candidate":"blocked","reason":str(exc)[:240]})
                record("rejected_patch",ticket=ticket,**details)
                return
        dump(done,{"candidate":url})
        record("pending_review",ticket=ticket,candidate=url,**details)
        return
    attempts=folder/'attempts.json'
    count=read(attempts) if attempts.exists() else 0
    if count>=3:
        record("needs_attention",ticket=ticket,**details)
        return
    dump(attempts,count+1)
    record("request_deepseek",ticket=ticket,**details)
    return pkg

if __name__=='__main__':
    must(len(sys.argv)==2 and sys.argv[1] in ('tick','init'),"use init or tick")
    with exclusive(STATE/'writer.lock'):
        try: data=tick(sys.argv[1]=='init')
        except Exception as error:
            record('error',reason=str(error)[:500])
            raise
    print(json.dumps(data or {'wakeAgent':False},ensure_ascii=False))

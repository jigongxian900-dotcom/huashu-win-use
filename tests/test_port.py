import ctypes, os, time, json, sys, subprocess, tempfile, unittest
from pathlib import Path
import win32gui as g, win32con as c
from contextlib import contextmanager
from PIL import Image
here=Path(__file__).resolve().parent
skill=Path(os.environ.get("PORT_TEST_ROOT",here.parent)).resolve()
sys.path.insert(0,str(skill/"scripts"))
import win
@contextmanager
def target(*args):
    p=subprocess.Popen([sys.executable,str(here/"target.py"),*args],stdout=subprocess.PIPE,text=True,creationflags=subprocess.CREATE_NO_WINDOW)
    h=int(p.stdout.readline())
    try:
        yield h
    finally:
        if g.IsWindow(h):
            g.PostMessage(h,c.WM_CLOSE,0,0)
        p.wait(timeout=12)
        p.stdout.close()
def run(*args,rc=(0,)):
    p=subprocess.run([sys.executable,str(skill/"scripts/win.py"),*map(str,args)],capture_output=True,encoding="utf8",timeout=12)
    assert p.returncode in rc,(p.returncode,p.stdout,p.stderr)
    return p.stdout
def val(h,n):
    e=g.GetDlgItem(h,n)
    buf=ctypes.create_unicode_buffer(300)
    ctypes.windll.user32.SendMessageW(e,c.WM_GETTEXT,300,buf)
    return buf.value
class NativeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir=Path(tmp.name)
    def test_probe(self):
        with target() as h:
            d=json.loads(run("probe",h))
            self.assertTrue(d['agent_desktop'])
            self.assertEqual(d['windows'][0]['hwnd'],h)
            self.assertNotEqual(d['windows'][0]['version'],'未知')
    def test_semantic(self):
        with target() as h:
            t=time.monotonic()
            d=json.loads(run("snapshot",h))
            print("snapshot %.3fs refs=%s"%(time.monotonic()-t,d.get('ref_count')),flush=True)
            self.assertEqual(d["engine"],"agent-desktop")
            node=next(x for x in d["tree"]["children"] if x.get("name")=="Verify")
            ref=node["ref_id"]
            self.assertEqual(json.loads(run("ref",h,"get",ref,"text"))["ok"],True)
            self.assertTrue(json.loads(run("ref",h,"is",ref,"enabled"))["ok"])
            t=time.monotonic()
            run("ref",h,"click",ref)
            print("click %.3fs"%(time.monotonic()-t),flush=True)
            time.sleep(.2)
            self.assertEqual(g.GetWindowText(h),"Huashu-Test-Clicked")
            self.assertNotEqual(h,g.GetForegroundWindow())
            self.assertFalse(ctypes.windll.user32.GetPropW(h,"HuashuForeground"),"fixture entered foreground")
            print("WM_ACTIVATE",bool(ctypes.windll.user32.GetPropW(h,"HuashuActivated")),"foreground at activation: false")
    def test_semantic_write(self):
        with target() as h:
            d=json.loads(run("snapshot",h))
            field=next(x for x in d["tree"]["children"] if x.get("role")=="textfield")
            run("ref",h,"set-value",field["ref_id"],"测试内容")
            self.assertEqual(val(h,101),"测试内容")
            self.assertEqual(val(h,103),"")
    def test_custom_window(self):
        with target("--plain") as h:
            d=json.loads(run("snapshot",h))
            self.assertEqual(d["engine"],"visual")
    def test_profile(self):
        from unittest.mock import patch
        from contextlib import redirect_stdout
        from io import StringIO
        with target() as h, patch.object(win,"_file_version",return_value="0.1"),patch.object(win,"_exe_path",return_value="app.exe"),patch.object(Path,"exists",return_value=True),patch.object(Path,"read_text",return_value='{"app.exe":"0.2"}'), redirect_stdout(StringIO()) as buf:
            win.cmd_probe([str(h)])
            self.assertEqual(json.loads(buf.getvalue())["windows"][0]["profile"],"changed")
    def test_two_edits(self):
        with target() as h:
            out=self.dir/"sub/中文 test"
            run("see",h,"--out",out)
            body=json.loads(Path(str(out)+".png.json").read_text(encoding="utf8"))
            els=[e for e in body["elements"] if e["role"]=="Edit"]
            self.assertEqual(len(els),2)
            ref=els[1]["ref"]+"@"+str(out)+".png.json"
            run("clickin",h,ref,"--dry")
            run("op",h,ref,"中文测试","--dry")
            self.assertEqual(val(h,103),"")
            out=run("op",h,ref,"中文测试","--bg","shot",self.dir/"after.png",rc=(0,2))
            self.assertIn("delivered_unverified",out)
            self.assertEqual(val(h,103),"中文测试")
            self.assertEqual(val(h,101),"")
            g.SetWindowPos(h,0,-5000,30,550,250,c.SWP_NOACTIVATE|c.SWP_NOZORDER)
            self.assertIn("stale_ref",run("op",h,ref,"X","--bg",rc=(2,)))
            self.assertEqual(val(h,103),"中文测试")
    def test_shot(self):
        with target() as h:
            path=self.dir/"sub/window.png"
            run("shot",h,"--out",path)
            with Image.open(path) as img: img.verify()
            run("shot",h,path/"impossible.png",rc=(1,))
            with Image.open(path) as img: img.verify()
    def test_timeout(self):
        from unittest.mock import patch
        with target() as h, patch.object(win,"_render",side_effect=lambda _:time.sleep(5)):
            path=self.dir/"old.png"
            path.write_bytes(b"sentinel")
            t=time.monotonic()
            with self.assertRaises(SystemExit) as caught:
                win.cmd_shot([str(h),str(path)])
            self.assertEqual(caught.exception.code,2)
            self.assertGreaterEqual(time.monotonic()-t,3)
            self.assertLess(time.monotonic()-t,6)
            self.assertEqual(path.read_bytes(),b"sentinel")
    def test_invalid_ref_actions(self):
        run("ref",1,"select","@test:e1",rc=(1,))
        run("ref",1,"scroll","@test:e1","bad",rc=(1,))
        run("ref",1,"type","@test:e1","--headed",rc=(1,))
        run("ref",1,"is","@test:e1","absent",rc=(1,))
    def test_modifier_order(self):
        from unittest.mock import patch
        calls=[]
        with patch.object(win.win32api,"keybd_event",side_effect=lambda *v:calls.append(v)), patch.object(win,"mark_synthetic"):
            win.key_global(86,["ctrl","shift"])
        self.assertEqual([e[0] for e in calls],[17,16,86,86,16,17])
        self.assertEqual([e[2] for e in calls],[0,0,0,2,2,2])
    def test_dry(self):
        self.assertIn("+ctrl+shift",run("key",1,86,"CTRL+shift","--dry"))
        self.assertIn("未知修饰键",run("key",1,86,"shfit","--dry",rc=(1,)))
        self.assertIn("refused",run("scroll",10,10,2,"--dry",rc=(2,)))
        run("ref",1,"click","@e1",rc=(1,))
    def test_fallback(self):
        from unittest.mock import patch
        from contextlib import redirect_stdout
        from io import StringIO
        with target() as h, patch.object(win,"desktop_cmd",return_value=None),redirect_stdout(StringIO()) as buf:
            win.cmd_snapshot([str(h)])
            self.assertEqual(json.loads(buf.getvalue())["engine"],"UIA")
    def test_overlay(self):
        self.assertIn("浮层",win.overlay_hint((1,2,"app","",0,0,1,1)))
        self.assertFalse(win.overlay_hint((1,2,"app","dialog",0,0,1,1)))
if __name__=="__main__": unittest.main(verbosity=2)

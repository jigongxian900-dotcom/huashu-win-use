"""No network, user desktop or real installation is mutated by this suite."""
from pathlib import Path
from unittest.mock import patch
import unittest, tempfile, sys, shutil, json, os
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"automation"))
import maintain as m
import deploy as d
A='a'*40
B='b'*40

class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.live=self.base/'live'
        self.candidate=self.base/'new'
        self.state=self.base/'state'
        for f in d.FILES+d.PRESERVE:
            d.write(self.live/f,(m.ROOT/f).read_bytes())
        shutil.copytree(self.live,self.candidate)
        d.write(self.candidate/'README.md',b"test update\n")
        d.dump(self.state/'installed.json',d.manifest(self.live,A))
    def install(self,check=d.smoke):
        return d.install(self.candidate,self.live,self.state,B,check)
    def test_upgrade_reentry(self):
        d.write(self.live/d.PRESERVE[0],b"my local profile")
        self.assertEqual(self.install(),"installed")
        self.assertEqual(self.install(),"current")
        self.assertEqual((self.live/d.PRESERVE[0]).read_bytes(),b"my local profile")
    def test_local_changes(self):
        d.write(self.live/'README.md',b"my edit")
        with self.assertRaisesRegex(ValueError,'local changes'):
            self.install()
        self.assertEqual((self.live/'README.md').read_bytes(),b"my edit")
    def test_bad_start_rollback(self):
        before=d.digest(self.live)
        d.write(self.candidate/'scripts/win.py',b'invalid !!!')
        with self.assertRaises(SyntaxError): self.install()
        self.assertEqual(d.digest(self.live),before)
        self.assertEqual(d.read(self.state/'installed.json')['commit'],A)
        with self.assertRaisesRegex(ValueError,'quarantined'):self.install()
    def test_crash_recovery(self):
        before=d.manifest(self.live,A)
        next_=d.manifest(self.candidate,B)
        shutil.copytree(self.live,self.state/'backups'/A)
        d.dump(self.state/'transaction.json',{'old':before,'new':next_})
        d.write(self.live/'README.md',b"test update\n")
        d.restore(self.live,self.state)
        self.assertEqual(d.digest(self.live),before['hashes'])
    def test_concurrent_writer(self):
        path=self.base/'lease'
        with d.exclusive(path):
            with self.assertRaises(d.win32file.error):
                with d.exclusive(path): pass
    def test_unknown_files_not_display(self):
        self.assertTrue(m.display_only(['README.md','assets/banner.png']))
        self.assertFalse(m.display_only(['README.md','scripts/mac.swift']))
        self.assertFalse(m.display_only(['SKILL.md']))
    def test_denied_paths_and_stale_answer(self):
        p={'ticket':'demo','base':A,'windows':{'scripts/win.py':'x'}}
        for ticket,name in [('stale','scripts/win.py'),('demo','../bad'),('demo','automation/maintain.py')]:
            with self.assertRaises(ValueError):
                m.apply_edits(p,dict(ticket=ticket,edits=[dict(file=name,old='x',new='y')]))
    def test_unique_replacement(self):
        name="scripts/win.py"
        p=dict(ticket="demo",base=A,windows={name:"a=0"})
        obj=dict(ticket="demo",edits=[dict(file=name,old="a=0",new="a=1")])
        with patch.object(m,"show",return_value=b"a=0\na=0\n"):
            with self.assertRaises(ValueError):m.apply_edits(p,obj)
        with patch.object(m,"show",return_value=b"a=0\n"):
            self.assertEqual(m.apply_edits(p,obj)[name],"a=1\n")
            obj["edits"][0]["new"]="???"
            with self.assertRaises(SyntaxError):m.apply_edits(p,obj)
    def test_mac_command_coverage(self):
        import win32gui
        sys.path.insert(0,str(m.ROOT/'scripts'))
        import win
        required=set('windows shot see clickin hoverin click hover scroll type key ax axset op shotfg open hud idle frontmost'.split())
        self.assertFalse(required-set(win.COMMANDS))
if __name__=='__main__': unittest.main(verbosity=2)

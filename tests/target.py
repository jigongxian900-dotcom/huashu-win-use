import win32gui as g, win32api as a, win32con as c, time, sys, json, ctypes
ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
def proc(h,m,w,l):
    if m==c.WM_ACTIVATE and (w & 65535):
        ctypes.windll.user32.SetPropW(h,"HuashuActivated",1)
        if g.GetForegroundWindow()==h:
            ctypes.windll.user32.SetPropW(h,"HuashuForeground",1)
    if m==c.WM_DESTROY:
        g.PostQuitMessage(0)
        return 0
    if m==c.WM_COMMAND and w==102:
        g.SetWindowText(h,"Huashu-Test-Clicked")
        return 0
    if m==c.WM_TIMER and w==1:
        g.DestroyWindow(h)
        return 0
    return g.DefWindowProc(h,m,w,l)
wc=g.WNDCLASS()
wc.lpszClassName="HuashuNativeTest"
wc.lpfnWndProc=proc
wc.hInstance=a.GetModuleHandle(None)
wc.hbrBackground=c.COLOR_WINDOW+1
g.RegisterClass(wc)
h=g.CreateWindowEx(c.WS_EX_NOACTIVATE,wc.lpszClassName,"Huashu-Test",c.WS_POPUP if "--plain" in sys.argv else c.WS_OVERLAPPEDWINDOW, -5000,30,500,260,0,0,wc.hInstance,None)
if "--plain" not in sys.argv:
    for j,(cl,title) in enumerate([("EDIT",""),("BUTTON","Verify"),("EDIT","")]):
        g.CreateWindowEx(0,cl,title,c.WS_VISIBLE|c.WS_CHILD|c.WS_BORDER|c.WS_TABSTOP,30,20+55*j,240,38,h,101+j,wc.hInstance,None)
g.ShowWindow(h,c.SW_SHOWNOACTIVATE)
g.UpdateWindow(h)
print(h,flush=True)
# A native message loop avoids adding a polling delay per UIA event.
ctypes.windll.user32.SetTimer(h, 1, 90000, 0)
g.PumpMessages()

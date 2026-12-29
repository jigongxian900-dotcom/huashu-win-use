# -*- coding: utf-8 -*-
# huashu-win-use 操控内核（huashu-mac-use 的 Windows 移植版）
# 原版: https://github.com/alchaincyf/huashu-mac-use （mac.swift, MIT）
# 移植: Python + pywin32/UIA/Pillow。用 build.cmd 装好依赖后直接 python win.py 使用。
#
# 设计原则（照搬原版，逐条保留）:
#   1. 教训进代码不进文档：坐标语义统一、截图失败自诊断、UIA 查两次、跨虚拟桌面拒绝写。
#   2. 退出码三态：0 成功 / 1 失败 / 2 拒绝或未知（refused/unknown）。上层不许把 2 当成功。
#   3. 所有坐标为「逻辑点」，屏幕尺寸运行时读取，不写死。
import ctypes, ctypes.wintypes as wt, json, os, re, struct, subprocess, sys, tempfile, time
import win32api, win32con, win32gui, win32process, win32ui
from PIL import Image, ImageDraw
import shutil, threading, queue, platform
from pathlib import Path
from contextlib import contextmanager

# Keep window rectangles, screenshot pixels and UIA bounds in the same space.
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except AttributeError:
    pass
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

USAGE = """\
  win version                              本机版本和语义引擎状态\n  win probe <hwnd|进程名|exe路径> [--cdp]   只读检查版本、同名窗口、应用档案与可用通道
  win snapshot <hwnd>                       同窗口 agent-desktop 快照，没有可用 ref 时查 UIA
  win ref <hwnd> <click|get|is|type|set-value|toggle|select|scroll> <@snapshot:eN> [值或属性]  仅语义方式\n  win check-update                          只查 Mac 上游版本标签，不下载或覆盖文件
用法（坐标三种写法通用：<=1 归一化 / >1 窗口内点数 / x y @截图.png 按图上像素；加 --dry 只解析不执行）:
  win windows [owner关键词] [--all]        列窗口：id(hwnd) / pid / owner / on(可见) / origin / 尺寸 / 标题
  win shot <hwnd> <路径>                   截单窗口（后台/被遮挡也能截）。失败自诊断，壳窗口自动改截兄弟窗口
  win shotfg <hwnd> <路径>                 先试后台，确认空图才借焦点并立刻还
  win see <hwnd|owner关键词> [--out 路径]   一次拿到：降采样截图 + 收据 + UIA 元素表（可用时）-> 之后用 eN@<json> 点
  win clickin <hwnd> <x y [@图] | eN@json> [--dry]   使用前台鼠标，可能改变焦点
  win hoverin <hwnd> <x> <y> [@图] [holdms]             真实悬停（组件库菜单要它）
  win click <pid> <x> <y> [@全屏图] [bg] [--dry]        全局坐标点击
  win hover <x> <y> [holdms]
  win scroll <x> <y> <dy> [dx] [steps]     真实滚轮（画布类应用）
  win type <pid> <文本> [global]           投递 Unicode（中文可用）
  win key <pid> <vkey> [ctrl+shift+alt+win] [--dry]  13=回车 27=Esc 8=退格 86=V
  win ax <pid>                             UIA 探测（内部查两次取最大）
  win axset <pid> <文本>                   仅给唯一可编辑控件设值并读回
  win op <hwnd> <x> <y> <文本> [@图] [send <sx> <sy>] [shot <路径>] [--bg|--fast] [--force] [--dry]
                                         默认只投递一次。坐标也可直接写 eN@see.png.json。
                                           (1) PostMessage 后台投递 -> 截图差分 -> 核对实际业务状态
                                           (2) 结果未知时停止回读，避免重复操作
                                          --bg 只走(1)不升级   --fast 跳过(1)直接借焦点   --force 不绕过焦点检查
  win hud <毫秒> [文案] [corner|glow|plain] 屏幕四角脉冲取景框，提示用户 agent 正在接管（鼠标穿透/不抢焦点）
                                         借焦点时自动闪。WIN_HUD=0 关闭；对屏幕捕获隐身（WDA_EXCLUDEFROMCAPTURE）
  win idle                                用户此刻在不在场：键鼠空闲秒数 + 前台窗口 + 借焦点锁归谁。动手前先问这一句
  win open <名称|路径> [--cdp 端口] [--relaunch] [--dry]   按名称解析路径启动；--cdp 带调试端口并等通
  win frontmost                           当前前台窗口标题
"""

def die(s, code=1):
    print(s)
    sys.exit(code)

# ---------------------------------------------------------------------------
# 窗口枚举
# ---------------------------------------------------------------------------
JUNK_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "DV2ControlHost",
    "XamlExplorerHostIslandWindow", "Windows.UI.Core.CoreWindow", "Button", "GDI+ Hook Window Class",
    "IME", "MSCTFIME UI", "tooltips_class32", "ToolbarWindow32", "NotifyIconOverflowWindow",
}
JUNK_TITLES = {"", "Program Manager", "Default IME", "Microsoft Text Input Application", "输入法"}

def owner_name(pid):
    """进程可执行文件名（去 .exe），失败返回 ?。"""
    try:
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        buf = ctypes.create_unicode_buffer(512)
        sz = ctypes.c_ulong(512)
        if kernel32.QueryFullProcessImageNameW(h.handle, 0, buf, ctypes.byref(sz)):
            return buf.value.replace("\\", "/").split("/")[-1].replace(".exe", "")
    except Exception:
        pass
    return "?"

def _enumerate():
    """返回 [(hwnd, pid, owner, title, x, y, w, h, cls, on)]。on=当前可见(非最小化)。"""
    out = []
    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        rect = win32gui.GetWindowRect(hwnd)
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        if w <= 0 or h <= 0:
            return True
        title = win32gui.GetWindowText(hwnd)
        cls = win32gui.GetClassName(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        # 最小化窗口 rect 被系统移到 (-32000,-32000)
        minz = win32gui.IsIconic(hwnd)
        if minz:
            rect = win32gui.GetWindowPlacement(hwnd)[-1]
        on = not minz
        out.append((hwnd, pid, owner_name(pid), title, rect[0], rect[1],
                    rect[2] - rect[0], rect[3] - rect[1], cls, on))
        return True
    win32gui.EnumWindows(cb, None)
    return out

def is_junk(t):
    hwnd, pid, owner, title, x, y, w, h, cls, on = t
    if cls in JUNK_CLASSES or title in JUNK_TITLES:
        return True
    if cls == "ApplicationFrameWindow" and not title:
        return True
    # 隐形坐标占位（-32000）且无标题
    if abs(x) > 20000 and not title:
        return True
    if w < 60 and h < 60 and not title:
        return True
    return False

def fmt(t):
    hwnd, pid, owner, title, x, y, w, h, cls, on = t
    return "id=%d pid=%d owner=%s on=%d origin=(%d,%d) %dx%d cls=%s title=%s" % (
        hwnd, pid, owner, 1 if on else 0, x, y, w, h, cls, title)

def receipt(t):
    hwnd, pid, owner, title, x, y, w, h, cls, on = t
    return "receipt=%d:%d:%d,%d,%dx%d" % (hwnd, pid, x, y, w, h)

def win_info(hwnd):
    # A targeted operation must not walk every unrelated app.
    try:
        if not win32gui.IsWindowVisible(hwnd):
            return None
        on = not win32gui.IsIconic(hwnd)
        l,t,r,b = win32gui.GetWindowRect(hwnd) if on else win32gui.GetWindowPlacement(hwnd)[-1]
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        cloak = wt.DWORD()
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd,14,ctypes.byref(cloak),4)==0 and cloak.value:
            on = False
        return (hwnd,pid,owner_name(pid),win32gui.GetWindowText(hwnd),l,t,r-l,b-t,
                win32gui.GetClassName(hwnd),on)
    except win32gui.error:
        return None

def all_windows():
    return _enumerate()

def is_onscreen(hwnd):
    t = win_info(hwnd)
    return bool(t and t[9])

# 稳定 origin：窗口激活后常有动画，连续两次一致才认（原版逻辑）
def stable_origin(hwnd):
    last = None
    for _ in range(90):
        t = win_info(hwnd)
        if not t:
            time.sleep(0.01)
            continue
        o = (t[4], t[5])
        if last is not None and abs(o[0] - last[0]) < 2 and abs(o[1] - last[1]) < 2:
            return o
        last = o
        time.sleep(0.01)
    return last

def virtual_screen():
    return (win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1))

# 屏幕是否锁定（winlogon 在焦点上即锁屏）
def screen_locked():
    fg = win32gui.GetForegroundWindow()
    _, pid = win32process.GetWindowThreadProcessId(fg)
    if owner_name(pid) == "LogonUI" or owner_name(pid) == "lockapp":
        return True
    return False
# -*- coding: utf-8 -*-
# Part2: 截图与图像判定

def checked_png(img, path):
    dst = Path(path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dst.parent, suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            img.save(f, format="PNG")
        with Image.open(tmp) as saved:
            saved.verify()
        os.replace(tmp, dst)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _render(hwnd):
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right-left, bottom-top
    if w <= 0 or h <= 0:
        return None
    dc = win32gui.GetWindowDC(hwnd)
    src = dst = bmp = None
    try:
        src = win32ui.CreateDCFromHandle(dc)
        dst = src.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(src, w, h)
        dst.SelectObject(bmp)
        if not user32.PrintWindow(hwnd, dst.GetSafeHdc(), 2):
            return None
        return Image.frombytes("RGB", (w,h), bmp.GetBitmapBits(True), "raw", "BGRX", 0, 1)
    finally:
        if dst: dst.DeleteDC()
        if src: src.DeleteDC()
        if bmp: win32gui.DeleteObject(bmp.GetHandle())
        win32gui.ReleaseDC(hwnd, dc)


def capture_window(hwnd, path):
    # PrintWindow is synchronous. Only the caller may publish a completed image.
    result = queue.Queue(maxsize=1)
    def worker():
        try:
            result.put(_render(hwnd))
        except Exception as exc:
            result.put(exc)
    threading.Thread(target=worker, daemon=True).start()
    try:
        img = result.get(timeout=3)
    except queue.Empty:
        die("effect=unverifiable PrintWindow 超时，停止操作并重新观察", 2)
    if isinstance(img, Exception) or img is None:
        return False
    checked_png(img, path)
    return True
def load_pixels(path, w):
    """缩到 w 宽后返回 (bytes, w, h)。"""
    try:
        img = Image.open(path).convert("RGB")
    except Exception:
        return None
    if img.width <= 0:
        return None
    h = max(1, int(w * img.height / img.width))
    img = img.resize((w, h), Image.LANCZOS)
    return (img.tobytes(), w, h)

def image_size(path):
    try:
        img = Image.open(path)
        return (img.width, img.height)
    except Exception:
        return None

def looks_blank(path):
    """判空用「全图颜色种类数」：渲染失败的窗口整图是纯色（白/黑），<6 种。
    Windows 上不再做顶部裁剪——Notepad 等 app 的文字紧贴内容区顶部，
    按原版裁顶部 18% 会把有文字的窗口误判成空（实测踩到）。"""
    r = load_pixels(path, 64)
    if not r:
        return True
    px, w, h = r
    seen = set()
    for i in range(0, w * h * 3, 3):
        seen.add((px[i] >> 4) << 8 | (px[i + 1] >> 4) << 4 | (px[i + 2] >> 4))
    return len(seen) < 6

def downsample(src, dst, width=1400):
    try:
        img = Image.open(src).convert("RGB")
    except Exception:
        return None
    w = min(width, img.width)
    h = max(1, img.height * w // img.width)
    img = img.resize((w, h), Image.LANCZOS)
    checked_png(img, dst)
    return (w, h)

def diff_report(before, after, hitX, hitY):
    """像素差分：只看「你点的那一块」。返回带 effect= 判定的多行文本。"""
    W = 160
    r1 = load_pixels(before, W); r2 = load_pixels(after, W)
    if not r1 or not r2 or len(r1[0]) != len(r2[0]):
        return "  \u26a0\ufe0f \u5dee\u5206\u4e0d\u53ef\u7528\uff08\u524d\u540e\u6709\u4e00\u5f20\u6ca1\u622a\u6210\uff09"
    pa, w, h = r1; pb = r2[0]
    rad = 0.12
    lx0 = int(max(0, hitX - rad) * w); lx1 = int(min(1, hitX + rad) * w)
    ly0 = int(max(0, hitY - rad) * h); ly1 = int(min(1, hitY + rad) * h)
    changed = 0; lc = 0; lt = 0
    minX, maxX, minY, maxY = w, -1, h, -1
    for y in range(h):
        row = y * w
        for x in range(w):
            i = (row + x) * 3
            d = abs(pa[i] - pb[i]) + abs(pa[i + 1] - pb[i + 1]) + abs(pa[i + 2] - pb[i + 2])
            inL = lx0 <= x < lx1 and ly0 <= y < ly1
            if inL:
                lt += 1
            if d > 24:
                changed += 1
                if inL:
                    lc += 1
                if x < minX: minX = x
                if x > maxX: maxX = x
                if y < minY: minY = y
                if y > maxY: maxY = y
    pct = changed * 100.0 / (w * h)
    lpct = lc * 100.0 / lt if lt > 0 else 0
    if changed == 0:
        return "  effect=suspected_noop 全窗 0% 变化。按可能性：\u2460\u5750\u6807\u6ca1\u843d\u5728\u63a7\u4ef6\u4e0a \u2461\u7a97\u53e3\u6ca1\u771f\u6b63\u6fc0\u6d3b \u2462\u63a7\u4ef6\u4e0d\u54cd\u5e94\u5408\u6210\u4e8b\u4ef6 \u2463\u622a\u56fe\u65e9\u4e8e\u5237\u65b0"
    out = "  \U0001f4cd 落点邻域(±12%%) 变化 %.1f%%  |  全窗 %.1f%%" % (lpct, pct)
    if lpct < 1.0:
        out += "\n  effect=suspected_noop 落点几乎没变，全窗变化集中在 (%.2f,%.2f)，多半是 app 自己的动画" % (
            (minX + maxX) / 2.0 / w, (minY + maxY) / 2.0 / h)
    elif lpct < 8.0:
        out += "\n  effect=partial 落点变化很小，可能只是焦点高亮/光标。看截图坐实"
    else:
        out += "\n  effect=confirmed 落点确实变了。仍需确认变的是「文字进去」不是「弹出了别的东西」"
    return out

def describe_shot(path):
    sz = image_size(path)
    size = "%dx%dpx" % sz if sz else "?"
    return "%s 判空=%s" % (size, "是（可能后台不渲染，试 shotfg 或 CDP）" if looks_blank(path) else "否")
# -*- coding: utf-8 -*-
# Part3: 在场闸 / 借焦点锁 / 遮挡闸 / 终端闸 / 坐标解析

TRAIL = os.path.join(tempfile.gettempdir(), "huashu-win-synthetic.trail")
FOCUS_LOCK = os.path.join(tempfile.gettempdir(), "huashu-win-focus.lock")
IDLE_NEED = 2.0
IDLE_WAIT = 15.0

def get_idle_seconds():
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    return (kernel32.GetTickCount() - lii.dwTime) / 1000.0

def mark_synthetic():
    """记下我们刚合成事件的时刻，排除它被误判成「用户在动」。"""
    try:
        with open(TRAIL, "w") as f:
            f.write(str(time.time()))
    except Exception:
        pass

def synthetic_ago():
    try:
        with open(TRAIL) as f:
            t = float(f.read().strip())
        d = time.time() - t
        return d if d >= 0 else None
    except Exception:
        return None

def user_idle():
    """用户真实动手距今几秒。两路信号都判定为自身尾迹时返回 3600（放行）。"""
    k = get_idle_seconds()          # 键鼠共用同一计时器（GetLastInputInfo）
    ago = synthetic_ago()
    def clean(v):
        if ago is not None and ago < 10 and abs(ago - v) < 0.8:
            return None            # 这一路是我们自己刚留下的
        return v
    vals = [clean(k)]
    vals = [v for v in vals if v is not None]
    return min(vals) if vals else 3600.0

def wait_user_idle(need=IDLE_NEED, max_wait=IDLE_WAIT):
    t0 = time.time()
    last = user_idle()
    while last < need:
        if time.time() - t0 >= max_wait:
            return (False, time.time() - t0, last)
        time.sleep(0.25)
        last = user_idle()
    return (True, time.time() - t0, last)

def lock_holder():
    try:
        with open(FOCUS_LOCK) as f:
            s = f.read().strip().split(":")
        pid, t = int(s[0]), float(s[1])
        age = time.time() - t
        if age > 30:
            return None
        # 持有者是否存活
        try:
            win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid).Close()
        except Exception:
            return None
        return (pid, age)
    except Exception:
        return None

def acquire_focus_lock(max_wait=5.0):
    t0 = time.time()
    while True:
        h = lock_holder()
        if h is None or h[0] == os.getpid():
            break
        if time.time() - t0 >= max_wait:
            return h[0]
        time.sleep(0.2)
    with open(FOCUS_LOCK, "w") as f:
        f.write("%d:%f" % (os.getpid(), time.time()))
    return None

def release_focus_lock():
    h = lock_holder()
    if h and h[0] == os.getpid():
        try:
            os.remove(FOCUS_LOCK)
        except Exception:
            pass

def top_window_at(x, y):
    """落点最上层顶层窗口。WindowFromPoint 返回子窗口时取 GA_ROOT。"""
    h = user32.WindowFromPoint(wt.POINT(int(x), int(y)))
    if not h:
        return None
    root = user32.GetAncestor(h, 2)   # GA_ROOT
    if not root:
        root = h
    t = win_info(root)
    return t

def overlay_hint(top):
    if not top or top[3].strip():
        return ""
    x, y, w, h = top[4:8]
    mon = win32api.MonitorFromPoint((x+w//2,y+h//2), 2)
    l,t,r,b = win32api.GetMonitorInfo(mon)["Monitor"]
    if w*h < 4 or (w >= .9*(r-l) and h >= .9*(b-t)):
        return f" 无标题浮层可能遮挡目标，先核实 hwnd={top[0]} pid={top[1]}，不自动关闭。"
    return ""


def checked_point(t, xs, ys, ref):
    c = resolve(xs, ys, t[6], t[7], ref, window=t)
    if not (0 <= c[0] < t[6] and 0 <= c[1] < t[7]):
        die("refused: 坐标在目标窗口外", 2)
    return c


def check_target(t):
    now = win_info(t[0])
    if not now or not now[9] or now[1] != t[1] or now[4:9] != t[4:9]:
        die("refused: 窗口已更换、隐藏或移动，请重新观察", 2)
SHELL_OWNERS = {"WindowsTerminal", "cmd", "powershell", "pwsh", "Code", "Cursor", "Windoze"}
def is_shellish(t):
    owner = t[2].lower()
    shells = {"windowsterminal", "cmd", "powershell", "pwsh", "code", "cursor", "conhost", "mintty", "bash", "zsh", "wt"}
    return owner in shells

# ---------------------------------------------------------------------------
# 坐标解析（全部命令共用）
# ---------------------------------------------------------------------------
def extract_ref(rest):
    for i, a in enumerate(rest):
        if a.startswith("@"):
            return rest.pop(i)[1:], rest
    return None, rest

def resolve(xs, ys, ww, wh, ref=None, window=None):
    """eN@json / @图按图上像素 / <=1 归一化 / >1 窗口内点数。返回 (x,y,note)。"""
    if xs.startswith("e") and "@" in xs:
        refname, jsonp = xs.split("@", 1)
        try:
            with open(jsonp, encoding="utf-8") as f:
                obj = json.load(f)
            el = next(e for e in obj["elements"] if e["ref"] == refname)
            if not window or obj["receipt"] != receipt(window) or not el["enabled"]:
                die("refused: stale_ref 窗口已变化或控件不可用，重新 see", 2)
            live = uia_elements(window[1], win_hwnd=window[0])
            if el not in live:
                die("refused: stale_ref 控件已变化，重新 see", 2)
            return (el["cx"], el["cy"], "\u5143\u7d20%s\u300c%s\u300d\u2192\u7a97\u53e3\u5185(%d,%d)" % (refname, el.get("title", ""), el["cx"], el["cy"]))
        except Exception:
            die("\u5728 %s \u91cc\u627e\u4e0d\u5230\u5143\u7d20 %s\uff08\u5148 win see \u751f\u6210\uff09" % (jsonp, refname), 2)
    x = float(xs); y = float(ys)
    if ref:
        sz = image_size(ref)
        if not sz:
            die("\u8bfb\u4e0d\u5230\u622a\u56fe %s" % ref)
        iw, ih = sz
        px, py = x * ww / iw, y * wh / ih
        return (px, py, "\u56fe\u4e0a(%.0f,%.0f)@%dx%d\u2192\u7a97\u53e3\u5185(%.0f,%.0f)" % (x, y, iw, ih, px, py))
    if x <= 1.0 and y <= 1.0 and ww > 0 and wh > 0:
        return (x * ww, y * wh, "\u5f52\u4e00\u5316(%.4f,%.4f)\u2192\u7a97\u53e3\u5185(%.0f,%.0f)" % (x, y, x * ww, y * wh))
    return (x, y, "\u7a97\u53e3\u5185\u7edd\u5bf9(%.0f,%.0f)" % (x, y))

def guard_on_screen(p, ctx=""):
    sw, sh = virtual_screen()
    if not win32api.MonitorFromPoint((int(p[0]),int(p[1])), 0):
        die("\u62d2\u7edd\u70b9\u51fb\u5c4f\u5e55\u5916\u5750\u6807 (%d,%d)\uff0c\u5c4f\u5e55 %dx%d\u3002%s" % (p[0], p[1], sw, sh, ctx), 2)

def presence_preview():
    v = user_idle()
    return "\u5728\u573a=pass(\u7a7a\u95f2%.1fs)" % v if v >= IDLE_NEED else "\u5728\u573a=WAIT(\u7528\u6237%.1fs\u524d\u52a8\u8fc7\uff0c\u6700\u591a\u7b49%.0fs)" % (v, IDLE_WAIT)

def lock_preview():
    h = lock_holder()
    return "\u501f\u7126\u70b9\u9501=HELD(pid %d)" % h[0] if h else "\u501f\u7126\u70b9\u9501=free"

def gate_user_presence(what, alt):
    passed, waited, last = wait_user_idle()
    if not passed:
        die("refused: 用户正在用电脑（%.1f 秒前还在动键鼠），等了 %.0f 秒仍未停手，没有打断他。\n%s%s\uff1b\u786e\u5b9e\u8981\u73b0\u5728\u505a\u52a0 --force" % (last, waited, what, alt), 2)
    if waited > 0.5:
        print("\u23f3 用户刚在动键鼠，等他停手 %.1f 秒后才动手" % waited)
# -*- coding: utf-8 -*-
# Part4: 事件投递（全局 SendInput + 后台 PostMessage）+ 窗口激活

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MK_LBUTTON = 0x0001
WM_CHAR = 0x0102
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101

class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]

class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]

class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]

class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]

def move_mouse(p):
    win32api.SetCursorPos((int(p[0]), int(p[1])))
    mark_synthetic()

def click_global(p):
    win32api.SetCursorPos((int(p[0]), int(p[1])))
    win32api.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    win32api.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    mark_synthetic()

def child_at(hwnd, wx, wy):
    left, top, _, _ = win32gui.GetWindowRect(hwnd)
    screen = (left + int(wx), top + int(wy))
    parent = hwnd
    for _ in range(20):
        x, y = win32gui.ScreenToClient(parent, screen)
        if not win32gui.PtInRect(win32gui.GetClientRect(parent), (x, y)):
            die("refused: 后台坐标不在客户区", 2)
        # Compare physical screen rectangles directly. ChildWindowFromPoint
        # may virtualize coordinates differently for a mixed-DPI target.
        matches = []
        child = win32gui.GetWindow(parent, win32con.GW_CHILD)
        while child:
            if win32gui.IsWindowVisible(child) and win32gui.PtInRect(win32gui.GetWindowRect(child),screen):
                matches.append(child)
            child = win32gui.GetWindow(child, win32con.GW_HWNDNEXT)
        if not matches:
            return parent, x, y
        if len(matches)!=1 or not win32gui.IsWindowEnabled(matches[0]):
            die("refused: 落点有重叠或禁用的子控件，请重新观察", 2)
        parent = matches[0]
    die("refused: 子窗口嵌套异常", 2)


def click_bg(hwnd, wx, wy):
    child, x, y = child_at(hwnd, wx, wy)
    lparam = (y << 16) | (x & 0xFFFF)
    win32gui.PostMessage(child, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
    time.sleep(0.05)
    win32gui.PostMessage(child, WM_LBUTTONUP, 0, lparam)
    return child

def hover_global(start, p, hold_ms, steps=8):
    for i in range(1, steps + 1):
        f = i / steps
        move_mouse((start[0] + (p[0] - start[0]) * f, start[1] + (p[1] - start[1]) * f))
        time.sleep(0.02)
    time.sleep(hold_ms / 1000.0)

def scroll_global(p, dy, dx=0, steps=6):
    move_mouse(p)
    time.sleep(0.12)
    for _ in range(steps):
        win32api.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, dy, 0)
        time.sleep(0.04)
    mark_synthetic()

MODIFIERS = {"ctrl": win32con.VK_CONTROL, "shift": win32con.VK_SHIFT,
             "alt": win32con.VK_MENU, "win": win32con.VK_LWIN}

def key_global(vk, mods):
    held = []
    try:
        for code in [MODIFIERS[m] for m in mods] + [vk]:
            win32api.keybd_event(code, 0, 0, 0)
            held.append(code)
        time.sleep(.03)
    finally:
        for code in reversed(held):
            win32api.keybd_event(code, 0, KEYEVENTF_KEYUP, 0)
        mark_synthetic()

def type_unicode_global(text):
    """SendInput KEYEVENTF_UNICODE：中文无需输入法，等价原版 keyboardSetUnicodeString。"""
    data = text.encode("utf-16-le")
    words = struct.unpack("<%dH" % (len(data)//2),data)
    for i in range(0,len(words),8):
        units = words[i:i+8]
        for down in (True, False):
            n = len(units)
            arr = (INPUT * n)()
            for j, ch in enumerate(units):
                arr[j].type = 1  # INPUT_KEYBOARD
                arr[j].ki.wVk = 0
                arr[j].ki.wScan = ch
                arr[j].ki.dwFlags = KEYEVENTF_UNICODE | (0 if down else KEYEVENTF_KEYUP)
            if user32.SendInput(n, ctypes.byref(arr), ctypes.sizeof(INPUT)) != n:
                die("effect=unverifiable 输入未完整投递，停止回读",2)
        time.sleep(0.01)
    mark_synthetic()

_EDIT_CLASSES = ("Edit", "RICHEDIT50W", "RichEditD2DPT", "Scintilla", "RichEdit20W", "RichEdit20A")

def _focused_edit(hwnd):
    """找目标窗口里当前有键盘焦点的编辑子控件；找不到回退第一个编辑子控件。"""
    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hwndActive", wt.HWND),
                    ("hwndFocus", wt.HWND), ("hwndCapture", wt.HWND), ("hwndMenuOwner", wt.HWND),
                    ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND), ("rcCaret", wt.RECT)]
    try:
        tid, _ = win32process.GetWindowThreadProcessId(hwnd)
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if user32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndFocus:
            if win32gui.IsChild(hwnd, gti.hwndFocus) and win32gui.GetClassName(gti.hwndFocus) in _EDIT_CLASSES:
                return gti.hwndFocus
    except Exception:
        pass
    first = [hwnd]
    def cb(h, _):
        if win32gui.GetClassName(h) in _EDIT_CLASSES:
            first.append(h)
        return True
    try:
        win32gui.EnumChildWindows(hwnd, cb, None)
    except Exception:
        pass
    if len(first) > 2:
        die("refused: 多个编辑控件，请按快照定位", 2)
    return first[-1]

def type_bg(hwnd, text, target=None):
    target = target or _focused_edit(hwnd)
    if target != hwnd and not win32gui.IsChild(hwnd, target):
        die("refused: 输入目标不属于该窗口", 2)
    units = []
    for ch in text:
        cp = ord(ch)
        if cp >= 0x10000:
            v = cp - 0x10000
            units.append(0xD800 + (v >> 10))
            units.append(0xDC00 + (v & 0x3FF))
        else:
            units.append(cp)
    for u in units:
        win32gui.PostMessage(target, WM_CHAR, u, 0)
    time.sleep(0.3)

def activate_window(hwnd):
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except win32gui.error:
        die("refused: 无法激活目标窗口", 2)
    time.sleep(.2)

def frontmost():
    fg = win32gui.GetForegroundWindow()
    if not fg:
        return "?"
    _, pid = win32process.GetWindowThreadProcessId(fg)
    return "%s(%s)" % (win32gui.GetWindowText(fg) or "?", owner_name(pid))
# -*- coding: utf-8 -*-
# Part5: UIA（Windows 无障碍树，等价原版 AX）。用 pywinauto(backend='uia')。

def _desktop_uia():
    from pywinauto import Desktop
    return Desktop(backend="uia")

ACTIONABLE = {"Button", "Edit", "CheckBox", "RadioButton", "ComboBox", "TabItem",
              "Hyperlink", "Slider", "MenuItem", "Spinner", "Text"}
EDITABLE = {"Edit", "Document"}

def _walk(element_info, depth, budget, visit):
    """UIA 元素树遍历，带深度/总数预算。返回 (visited, aborted)。"""
    visited = 0
    try:
        for ei in element_info.children():
            if depth > 12 or visited >= budget:
                return (visited, True)
            visited += 1
            if not visit(ei):
                return (visited, False)
            sub, ab = _walk(ei, depth + 1, budget - visited, visit)
            visited += sub
            if ab:
                return (visited, True)
    except Exception:
        pass
    return (visited, False)

def uia_count_editables(pid, print_them=False):
    try:
        d = _desktop_uia()
        wins = d.windows(process=pid)
    except Exception:
        return 0
    n = 0
    def visit(ei):
        nonlocal n
        try:
            ct = ei.control_type
            if ct in EDITABLE:
                n += 1
                if print_them and n <= 5:
                    print("  可编辑: %s %s" % (ct, ei.name or ""))
        except Exception:
            pass
        return True
    for w in wins:
        try:
            _walk(w.element_info, 0, 6000, visit)
        except Exception:
            pass
    return n

def uia_elements(pid, max_elems=150, win_hwnd=None):
    """返回 [{ref,role,title,cx,cy,enabled}]，坐标已折算成窗口内坐标。"""
    try:
        d = _desktop_uia()
        wins = [d.window(handle=win_hwnd).wrapper_object()] if win_hwnd else d.windows(process=pid)
    except Exception:
        return []
    if win_hwnd:
        wins = [w for w in wins if w.handle == win_hwnd]
    elements = []
    wx = wy = 0
    if win_hwnd:
        t = win_info(win_hwnd)
        if t:
            wx, wy = t[4], t[5]
    def visit(ei):
        nonlocal elements
        if len(elements) >= max_elems:
            return False
        try:
            ct = ei.control_type
            if ct not in ACTIONABLE:
                return True
            try:
                r = ei.rectangle
            except Exception:
                return True
            if r.width() <= 0 or r.height() <= 0:
                return True
            cx = r.left + r.width() / 2 - wx
            cy = r.top + r.height() / 2 - wy
            title = ei.name or ""
            en = True
            try:
                en = ei.enabled
            except Exception:
                pass
            elements.append({"ref": "e%d" % (len(elements) + 1), "role": ct,
                             "title": title[:40], "cx": int(cx), "cy": int(cy),
                             "enabled": bool(en)})
        except Exception:
            pass
        return True
    for w in wins:
        _walk(w.element_info, 0, 4000, visit)
        if len(elements) >= max_elems:
            break
    return elements

def uia_set_text(pid, text):
    from pywinauto.controls.uiawrapper import UIAWrapper
    try:
        targets = [ei for w in _desktop_uia().windows(process=pid)
                   for ei in _all_descendants(w.element_info, 4000)
                   if ei.control_type in EDITABLE and ei.enabled and ei.visible]
        if len(targets)!=1:
            return False, "", "请使用唯一的语义引用"
        field = UIAWrapper(targets[0]).iface_value
        field.SetValue(text)
        return field.CurrentValue == text, "", "已回读核对"
    except Exception:
        return False, "", "无法确认，不自动重试"

def _all_descendants(element_info, budget):
    out = []
    def visit(ei):
        if len(out) >= budget:
            return False
        out.append(ei)
        return True
    _walk(element_info, 0, budget, visit)
    return out
# -*- coding: utf-8 -*-
# Part6: HUD —— 屏幕四角脉冲取景框（win hud 子进程入口）
# 约束：鼠标穿透(WS_EX_TRANSPARENT) · 永不抢焦点 · 对屏幕捕获隐身(WDA_EXCLUDEFROMCAPTURE)

WDA_EXCLUDEFROMCAPTURE = 0x00000011
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
LWA_ALPHA = 0x00000002

_g = {"hwnd": None, "style": "corner", "text": "", "pulse": 1.0, "t0": time.time(), "ms": 1600, "hdc": None}

def _draw_corner(dc, x0, y0, x1, y1, alpha):
    import win32gui, win32con, win32api
    w, h = x1 - x0, y1 - y0
    arm, t = 110, 9
    pen = win32gui.CreatePen(win32con.PS_SOLID, t, win32api.RGB(217, 89, 46))
    old = win32gui.SelectObject(dc, pen)
    for (cx, cy, dx, dy) in [(x0 + 2, y0 + 2, 1, 1), (x1 - 2, y0 + 2, -1, 1),
                             (x0 + 2, y1 - 2, 1, -1), (x1 - 2, y1 - 2, -1, -1)]:
        win32gui.MoveToEx(dc, cx + arm * dx, cy, None)
        win32gui.LineTo(dc, cx, cy)
        win32gui.LineTo(dc, cx, cy + arm * dy)
    win32gui.SelectObject(dc, old)
    win32gui.DeleteObject(pen)

def _wndproc(hwnd, msg, wparam, lparam):
    import win32gui, win32con, win32api
    if msg == win32con.WM_PAINT:
        ps = win32gui.BeginPaint(hwnd)
        dc = win32gui.GetDC(hwnd)
        rect = win32gui.GetClientRect(hwnd)
        _draw_corner(dc, 0, 0, rect[2], rect[3], _g["pulse"])
        if _g["text"]:
            win32gui.SetTextColor(dc, win32api.RGB(255, 255, 255))
            win32gui.TextOut(dc, rect[2] // 2 - 120, rect[3] - 70, _g["text"], len(_g["text"]))
        win32gui.ReleaseDC(hwnd, dc)
        win32gui.EndPaint(hwnd, ps)
        return 0
    if msg == win32con.WM_TIMER:
        el = time.time() - _g["t0"]
        if el * 1000 >= _g["ms"]:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            return 0
        _g["pulse"] = 0.30 + 0.70 * abs(__import__("math").sin(el * 5.0))
        alpha = int(255 * _g["pulse"])
        ctypes.windll.user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)
        win32gui.InvalidateRect(hwnd, None, True)
        return 0
    if msg == win32con.WM_CLOSE:
        win32gui.DestroyWindow(hwnd)
        return 0
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

def show_hud(ms, text, style="corner"):
    import win32gui, win32con
    wc = win32gui.WNDCLASS()
    wc.hInstance = win32api.GetModuleHandle(None)
    wc.lpszClassName = "HuashuHUD"
    wc.lpfnWndProc = _wndproc
    wc.hbrBackground = win32con.COLOR_WINDOW + 1
    wc.hCursor = 0
    try:
        win32gui.RegisterClass(wc)
    except Exception:
        pass
    sw, sh = virtual_screen()
    hwnd = win32gui.CreateWindowEx(
        WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
        "HuashuHUD", "", win32con.WS_POPUP, 0, 0, sw, sh, 0, 0, wc.hInstance, None)
    _g["hwnd"] = hwnd; _g["text"] = text; _g["ms"] = ms; _g["style"] = style; _g["t0"] = time.time()
    # 对屏幕捕获隐身（取证截图不带 HUD）
    ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    win32gui.SetTimer(hwnd, 1, 33, None)
    win32gui.PumpMessages()
# -*- coding: utf-8 -*-
# Part7: shotSmart（兄弟窗口回退 + Chromium 探测 + 存活 CDP 端口） + 读命令

def siblings(t):
    hwnd, pid, owner, title, x, y, w, h, cls, on = t
    out = []
    for s in _enumerate():
        if s[0] == hwnd:
            continue
        if abs(s[4] - x) < 3 and abs(s[5] - y) < 3 and abs(s[6] - w) < 3 and abs(s[7] - h) < 3:
            if s[1] == pid:
                out.append(s)
    return out

def is_chromium_family(pid):
    """Chromium 系检测：可执行文件同目录有没有 chrome_elf.dll / resources.pak / electron.exe。
    比查进程树可靠（跟原版 probe.sh 查 Frameworks 同理）。"""
    try:
        path = _exe_path(pid)
        if not path:
            return False
        d = os.path.dirname(path)
        base = os.path.basename(path).lower()
        if base in ("chrome.exe", "msedge.exe", "electron.exe", "chrome_proxy.exe"):
            return True
        return (os.path.isfile(os.path.join(d, "chrome_elf.dll"))
                or os.path.isfile(os.path.join(d, "resources.pak"))
                or os.path.isfile(os.path.join(d, "electron.exe")))
    except Exception:
        return False

def _exe_path(pid):
    try:
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        buf = ctypes.create_unicode_buffer(512)
        sz = ctypes.c_ulong(512)
        if kernel32.QueryFullProcessImageNameW(h.handle, 0, buf, ctypes.byref(sz)):
            return buf.value
    except Exception:
        pass
    return None

def live_cdp_port(pid):
    """扫进程族 LISTEN 端口，认得 CDP 的返回端口号。--noproxy 防本地代理吞掉。"""
    try:
        ps = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return None
    pids = {pid}
    ports = set()
    for line in ps.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "TCP" and parts[3] == "LISTENING":
            try:
                p = int(parts[4])
            except Exception:
                continue
            if p in pids:
                try:
                    port = int(parts[1].rsplit(":", 1)[-1])
                    ports.add(port)
                except Exception:
                    pass
    for port in ports:
        try:
            r = subprocess.run(["curl", "-s", "--noproxy", "*", "-m", "2",
                                "http://127.0.0.1:%d/json/version" % port],
                               capture_output=True, text=True, timeout=5).stdout
            if "webSocketDebuggerUrl" in r:
                return port
        except Exception:
            pass
    return None

def shot_smart(hwnd, path):
    """截窗，失败自诊断并给出 CDP 配方。返回 (实际截到的 t, 附加说明)。"""
    t = win_info(hwnd)
    if not t:
        die("\u7a97\u53e3 %d \u4e0d\u5b58\u5728\u6216 id \u5df2\u8fc7\u671f \u2192 win windows \u91cd\u53d6" % hwnd)
    if screen_locked():
        die("\u5c4f\u5e55\u5df2\u9501\u5b9a\uff1a\u622a\u56fe\u5fc5\u8d25\uff08CDP / UIA \u4e0d\u53d7\u5f71\u54cd\uff09\u3002\u89e3\u9501\u540e\u91cd\u8bd5\u6216\u6539\u8d70 CDP shot", 2)
    if capture_window(hwnd, path):
        return (t, "")
    for s in siblings(t):
        if capture_window(s[0], path):
            return (s, "\n  \u2139\ufe0f \u58f3\u7a97\u53e3\u622a\u4e0d\u5230\uff0c\u5df2\u6539\u622a\u540c\u4f4d\u7f6e\u5144\u5f1f\u7a97\u53e3 id=%d\uff08%s\uff09\u3002\u4ee5\u540e\u76f4\u63a5\u7528\u8fd9\u4e2a id" % (s[0], s[2]))
    if is_chromium_family(t[1]):
        cdpjs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cdp.js")
        head = "\u7a97\u53e3 %d\uff08%s\uff09\u622a\u4e0d\u5230\uff1a\u5b83\u662f Chromium \u7cfb\uff08Electron/CEF\uff09\uff0c\u540e\u53f0\u4e0d\u4fdd\u7559\u6e32\u67d3\u5e27 \u2192 PrintWindow \u8fd9\u6761\u8def\u5bf9\u5b83\u65e0\u89e3\u3002\u6539\u8d70 CDP\uff08\u4e0d\u53d7\u906e\u6321\u5f71\u54cd\uff09\uff1a\n" % (hwnd, t[2])
        port = live_cdp_port(t[1])
        if port:
            die(head + "  \u5b83\u5df2\u7ecf\u5f00\u7740 CDP \u7aef\u53e3 %d\uff0c\u65e0\u9700\u91cd\u542f\uff1a\n  node %s %d shot auto <%s>" % (port, cdpjs, port, path), 2)
        die(head + "  win open \"%s\" --cdp 9333 --relaunch   # \u26a0\ufe0f \u4f1a\u91cd\u542f\u5b83\uff0c\u672a\u4fdd\u5b58\u5185\u5bb9\u4f1a\u4e22\uff0c\u5148\u8ddf\u7528\u6237\u8bf4\n  node %s 9333 shot auto <%s>" % (t[2], cdpjs, path), 2)
    die("\u7a97\u53e3 %d\uff08%s\uff09\u622a\u4e0d\u5230\uff0c\u4e14\u6ca1\u6709\u53ef\u7528\u7684\u5144\u5f1f\u7a97\u53e3\u3002\u53ef\u80fd\uff1a\u4ece\u672a\u6e32\u67d3\u8fc7\u6216\u5df2\u6700\u5c0f\u5316 \u2192 \u8ba9\u5b83\u663e\u793a\u4e00\u6b21" % (hwnd, t[2]), 1)
# -*- coding: utf-8 -*-
# Part8: 命令实现（读侧）

def cmd_windows(rest):
    all_flag = "--all" in rest
    rest = [a for a in rest if a != "--all"]
    filt = rest[0] if rest else None
    hidden = 0
    for t in sorted(_enumerate(), key=lambda x: (x[2].lower(), -x[0])):
        if filt and filt.lower() not in t[2].lower() and filt.lower() not in t[3].lower():
            continue
        if not all_flag and is_junk(t):
            hidden += 1
            continue
        print(fmt(t))
    if hidden:
        print("（已隐藏 %d 个系统残留/浮层窗口，--all 显示）" % hidden)

def shot_args(rest):
    if len(rest)==3 and rest[1]=="--out":
        rest = [rest[0], rest[2]]
    if len(rest)!=2:
        die("用法: win shot|shotfg <hwnd> [--out] <路径>")
    return int(rest[0]), rest[1]


def cmd_shot(rest):
    hwnd, path = shot_args(rest)
    t, note = shot_smart(hwnd, path)
    print(f"shot id={t[0]} -> {path}  {describe_shot(path)}  {receipt(t)}{note}")
    if looks_blank(path):
        die("effect=unverifiable 截图疑似空白，请另行核实", 2)


@contextmanager
def focus_session(hwnd, label):
    holder = acquire_focus_lock()
    if holder:
        die(f"refused: pid {holder} 正在借用焦点", 2)
    prev = None
    try:
        gate_user_presence(label, alt="稍后再试")
        prev = win32gui.GetForegroundWindow()
        flash_hud(label, 1200)
        if prev != hwnd:
            activate_window(hwnd)
        if win32gui.GetForegroundWindow() != hwnd:
            die("refused: 目标没有取得焦点", 2)
        yield
    finally:
        if prev and prev != hwnd and win32gui.GetForegroundWindow()==hwnd:
            restore_prev(prev, False, hwnd)
        release_focus_lock()


def cmd_shotfg(rest):
    hwnd, out = shot_args(rest)
    t, note = shot_smart(hwnd, out)
    if not looks_blank(out):
        print("\u622a\u56fe: %s %s\n\u540e\u53f0\u76f4\u63a5\u622a\u5230\uff0c\u672a\u52a8\u7126\u70b9 \u2705 %s%s" % (out, describe_shot(out), receipt(t), note))
        return
    with focus_session(t[0], "窗口截图"):
        for _ in range(3):
            time.sleep(.12)
            if capture_window(t[0], out) and not looks_blank(out):
                print(f"截图: {out} {receipt(t)}")
                return
        die("effect=unverifiable 仍无有效截图", 2)

def cmd_see(rest):
    out = None
    if "--out" in rest:
        i = rest.index("--out")
        if i + 1 < len(rest):
            out = rest[i + 1]
            rest = rest[:i] + rest[i + 2:]
    if not rest:
        die("\u7528\u6cd5: win see <hwnd|owner\u5173\u952e\u8bcd> [--out \u8def\u5f84]")
    target = None
    try:
        hwnd = int(rest[0])
        target = win_info(hwnd)
    except ValueError:
        cands = [t for t in _enumerate() if not is_junk(t) and rest[0].lower() in t[2].lower()]
        if not cands:
            die("\u6ca1\u6709 owner \u542b\u300c%s\u300d\u7684\u7a97\u53e3 \u2192 win windows \u770b\u770b" % rest[0])
        if len(cands) != 1:
            die("refused: 同名窗口不唯一，请选定 hwnd",2)
        target = cands[0]
    if not target:
        die("\u7a97\u53e3 %d \u4e0d\u5b58\u5728" % hwnd)
    out_path = out or os.path.join(tempfile.gettempdir(), "see-%d.png" % target[0])
    if not out_path.lower().endswith(".png"):
        out_path += ".png"
    with tempfile.TemporaryDirectory() as td:
        raw = os.path.join(td, "raw.png")
        t, note = shot_smart(target[0], raw)
        ds = downsample(raw, out_path, 1400)
    if not ds:
        die("\u964d\u91c7\u6837\u5931\u8d25")
    print("\u622a\u56fe: %s %dx%dpx\uff08\u70b9\u5b83\uff1awin clickin %d <\u56fe\u4e0ax> <\u56fe\u4e0ay> @%s\uff09" % (out_path, ds[0], ds[1], t[0], out_path))
    print(receipt(t) + ("" if is_onscreen(t[0]) else "  \u26a0\ufe0f \u4e0d\u53ef\u89c1\uff08\u6700\u5c0f\u5316/\u4e0d\u5728\u5f53\u524d\u684c\u9762\uff09\uff1a\u8bfb\u53ef\u4ee5\uff0c\u5199\u53ea\u80fd\u8d70 CDP \u6216 win op") + note)
    if looks_blank(out_path):
        print("\u26a0\ufe0f \u56fe\u5224\u7a7a\uff1a\u540e\u53f0\u4e0d\u6e32\u67d3\uff0c\u6539 win shotfg \u6216 cdp.js shot")
    # UIA 元素表
    elements = uia_elements(t[1], 150, win_hwnd=t[0])
    jsonp = out_path + ".json"
    obj = {"receipt": receipt(t), "window": {"id": t[0], "pid": t[1], "w": t[6], "h": t[7]}, "elements": elements}
    with open(jsonp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    if not elements:
        print("无可用 UIA 元素，按新截图定位。")
    else:
        print(f"UIA 元素表 {len(elements)} 个，引用示例 e1@{jsonp}")
        for e in elements:
            dis = " [disabled]" if not e["enabled"] else ""
            print("  %s %s \u201c%s\u201d (%d,%d)%s" % (e["ref"], e["role"], e["title"], e["cx"], e["cy"], dis))
    if looks_blank(out_path):
        die("effect=unverifiable 截图疑似空白，勿按图操作", 2)

def cmd_idle(rest):
    s = user_idle()
    fg = frontmost()
    verdict = "\U0001f534 \u7528\u6237\u5728\u573a\uff08\u501f\u7126\u70b9\u6863\u4f1a\u5148\u7b49\u4ed6\u505c\u624b\uff0c\u6700\u591a %d \u79d2\uff09" % IDLE_WAIT if s < IDLE_NEED else "\U0001f7e2 \u7528\u6237\u7a7a\u95f2\uff08\u501f\u7126\u70b9\u6863\u53ef\u76f4\u63a5\u8d70\uff09"
    print("\u952e\u9f20\u7a7a\u95f2 %.1f \u79d2\uff08\u9608\u503c %.0f\uff09  \u524d\u53f0: %s\n%s" % (s, IDLE_NEED, fg, verdict))
    h = lock_holder()
    if h:
        print("\U0001f512 \u501f\u7126\u70b9\u9501\u88ab pid %d \u6301\u6709 %.1f \u79d2\u524d\u53d6\u5f97" % (h[0], h[1]))
    else:
        print("\U0001f513 \u501f\u7126\u70b9\u9501\u7a7a\u95f2")
    print("\u6ce8\uff1a\u8bfb\u64cd\u4f5c\uff08windows/shot/see/ax/CDP\uff09\u4e0d\u770b\u8fd9\u4e2a\u95f8\uff0c\u4efb\u4f55\u65f6\u5019\u90fd\u80fd\u8dd1")

def cmd_frontmost(rest):
    print(frontmost())

def flash_hud(text, ms=1600):
    """借焦点/接管屏幕前闪一下。子进程异步跑；WIN_HUD=0 关掉。"""
    if os.environ.get("WIN_HUD") == "0":
        return
    exe = sys.executable
    try:
        subprocess.Popen([exe, os.path.abspath(__file__), "hud", str(ms), text],
                         creationflags=subprocess.CREATE_NO_WINDOW)
    except Exception:
        pass

def cmd_hud(rest):
    ms = int(float(rest[0])) if rest and rest[0].lstrip("-").isdigit() or (rest and _isnum(rest[0])) else 1600
    text = rest[1] if len(rest) > 1 else "huashu-win-use \u6b63\u5728\u63a5\u7ba1\u5c4f\u5e55"
    style = rest[2] if len(rest) > 2 else os.environ.get("WIN_HUD_STYLE", "corner")
    show_hud(ms, text, style)

def _isnum(s):
    try:
        float(s)
        return True
    except Exception:
        return False
# -*- coding: utf-8 -*-
# Part9: 写命令（走全局流的过闸；后台直投不过闸）

def cmd_clickin(rest, hover=False):
    dry = "--dry" in rest
    rest = [a for a in rest if a != "--dry"]
    ref, rest = extract_ref(rest)
    if len(rest) >= 2 and re.match(r"^e\d+@", rest[1]):
        rest.insert(2, "0")
    if len(rest) < 3:
        die("用法: win clickin|hoverin <hwnd> <x y | eN@see.json> [--dry]")
    hwnd = int(rest[0])
    t = win_info(hwnd)
    if not t:
        die("\u7a97\u53e3 %d \u4e0d\u5b58\u5728\uff08\u53ef\u80fd\u5df2\u5173\u95ed\u6216 id \u8fc7\u671f\uff09" % hwnd)
    c = checked_point(t, rest[1], rest[2], ref)
    edge = ""
    if c[0] < 8 and c[1] < 8:
        edge = "  \u26a0\ufe0f \u843d\u70b9\u8d34\u7740\u7a97\u53e3\u5de6\u4e0a\u89d2\uff0c\u5927\u6982\u7387\u5750\u6807\u7b97\u9519"
    gp = (t[4] + c[0], t[5] + c[1])
    if dry:
        print("dry: %s \u7a97\u53e3%d %s on=%d%s" % ("hoverin" if hover else "clickin", hwnd, c[2], 1 if is_onscreen(hwnd) else 0, edge))
        g = "  \u95f8\u9884\u68c0: \u53ef\u89c1=" + ("pass" if is_onscreen(hwnd) else "BLOCK(\u6700\u5c0f\u5316/\u4e0d\u5728\u5f53\u524d\u684c\u9762)")
        top = top_window_at(gp[0], gp[1])
        if top and top[0] != hwnd:
            g += "  \u906e\u6321=BLOCK(\u4e0a\u5c42\u662f\u300c%s\u300d\u7a97\u53e3 %d)" % (top[2], top[0]) + overlay_hint(top)
        else:
            g += "  \u906e\u6321=pass"
        g += "  " + presence_preview()
        print(g)
        if "--force" in rest:
            print("  仍会检查目标身份和前台状态")
        return
    if not is_onscreen(hwnd):
        die("refused: \u7a97\u53e3 %d\uff08%s\uff09\u6700\u5c0f\u5316/\u4e0d\u5728\u5f53\u524d\u684c\u9762\uff0c\u5408\u6210\u4e8b\u4ef6\u4f1a\u6253\u5230\u522b\u7684\u7a97\u53e3\u4e0a\u3002\u7528 win op\uff08\u4f1a\u6fc0\u6d3b\uff09\u3001CDP\uff0c\u6216\u8bf7\u7528\u6237\u628a\u5b83\u79fb\u5230\u5f53\u524d\u684c\u9762" % (hwnd, t[2]), 2)
    guard_on_screen(gp, "\u591a\u534a\u662f\u6fc0\u6d3b\u540e\u7a97\u53e3\u4ecd\u5728\u52a8\u753b\u3002\u7b49 1 \u79d2\u91cd\u8dd1")
    if "--force" not in rest:
        top = top_window_at(gp[0], gp[1])
        if top and top[0] != hwnd:
            die("refused: occluded \u843d\u70b9 (%d,%d) \u4e0a\u5c42\u662f\u300c%s\u300d\u7684\u7a97\u53e3 %d\uff0c\u70b9\u4e0b\u53bb\u4f1a\u622a\u5230\u5b83\u800c\u4e0d\u662f\u76ee\u6807 %s\u3002\n\u7528 win op\uff08\u4f1a\u6fc0\u6d3b\u76ee\u6807\uff09\u3001CDP\uff0c\u6216\u8bf7\u7528\u6237\u628a\u76ee\u6807\u7a97\u53e3\u79fb\u5230\u6700\u524d\uff1b\u786e\u8ba4\u8981\u70b9\u52a0 --force" % (gp[0], gp[1], top[2], top[0], t[2]) + overlay_hint(top), 2)
    gate_user_presence("%s \u8d70\u5168\u5c40\u4e8b\u4ef6\u6d41\uff0c\u8ddf\u4ed6\u5171\u7528\u540c\u4e00\u4e2a\u9f20\u6807\u6307\u9488\u3002" % ("hoverin" if hover else "clickin"), alt="\u6539\u8d70 CDP \u6216 win op --bg")
    check_target(t)
    top = top_window_at(*gp)
    if not top or top[0] != hwnd:
        die("refused: 落点窗口变化" + overlay_hint(top), 2)
    if hover:
        hold = 700
        if len(rest) > 3 and _isnum(rest[3]):
            hold = int(float(rest[3]))
        start = win32api.GetCursorPos()
        hover_global(start, gp, hold)
        print("hovered %s held %dms \u2014 \u5149\u6807\u7559\u5728\u539f\u5730\uff0c\u540e\u7eed click \u53ef\u76f4\u63a5\u70b9\u5f39\u51fa\u9879" % (c[2], hold))
    else:
        saved = win32api.GetCursorPos()
        click_global(gp)
        move_mouse(saved)
        print("clicked %s \u2192 \u5168\u5c40(%d,%d) pid %d%s\n\u2192 \u5fc5\u987b\u56de\u8bfb\uff1awin shot %d <\u8def\u5f84>\uff0c\u770b\u5e94\u7528\u72b6\u6001\u6307\u793a\u5668\u4e0d\u662f\u770b\u6709\u6ca1\u6709\u5b57" % (c[2], gp[0], gp[1], t[1], edge, hwnd))

def cmd_click(rest):
    is_click = True
    if len(rest) < 3:
        die("\u7528\u6cd5: win click <pid> <x> <y> [@\u5168\u5c4f\u56fe] [bg] [--dry]")
    dry = "--dry" in rest; rest = [a for a in rest if a != "--dry"]
    ref, rest = extract_ref(rest)
    pid = int(rest[0])
    sw, sh = virtual_screen()
    c = resolve(rest[1], rest[2], sw, sh, ref)
    guard_on_screen(c[:2], "")
    bg = len(rest) > 3 and rest[3] == "bg"
    gp = (int(c[0]), int(c[1]))
    if dry:
        print("dry: click \u5168\u5c40 %s%s" % (c[2], " postToPid" if bg else ""))
        if not bg:
            top = top_window_at(gp[0], gp[1])
            print("  \u95f8\u9884\u68c0: \u843d\u70b9\u4e0a\u5c42=" + (("\u662f\u76ee\u6807 pid %d" % pid) if (top and top[1] == pid) else "BLOCK(\u300c%s\u300dpid %d)" % (top[2], top[1]) if top else "\u65e0\u7a97\u53e3") + "  " + presence_preview())
        return
    if not bg and "--force" not in rest:
        top = top_window_at(gp[0], gp[1])
        if top and top[1] != pid:
            die("refused: occluded \u843d\u70b9 (%d,%d) \u4e0a\u5c42\u662f\u300c%s\u300d(pid %d)\uff0c\u4e0d\u662f\u76ee\u6807 pid %d\u3002\u70b9\u4e0b\u53bb\u4f1a\u622a\u5230\u5b83\u3002\n\u6539 win clickin\uff08\u6309\u7a97\u53e3\u5b9a\u4f4d\uff09\u6216 CDP\uff1b\u786e\u8ba4\u8981\u70b9\u52a0 --force" % (gp[0], gp[1], top[2], top[1], pid) + overlay_hint(top), 2)
    if not bg:
        gate_user_presence("\u5168\u5c40\u5750\u6807\u70b9\u51fb/\u60ac\u505c\u8ddf\u7528\u6237\u5171\u7528\u540c\u4e00\u4e2a\u9f20\u6807\u6307\u9488\u3002", alt="\u6539 win clickin\uff08\u6309\u7a97\u53e3\u5b9a\u4f4d\uff09\u6216 CDP")
    saved = win32api.GetCursorPos()
    if bg:
        t = top_window_at(*gp)
        if not t or t[1] != pid:
            die("refused: 后台落点不属于指定进程", 2)
        click_bg(t[0], gp[0]-t[4], gp[1]-t[5])
        print("delivered_unverified 后台已投递，请回读")
    else:
        top = top_window_at(*gp)
        if not top or top[1] != pid:
            die("refused: 落点窗口变化" + overlay_hint(top), 2)
        click_global(gp)
        move_mouse(saved)
        print("clicked %s global -> pid %d" % (c[2], pid))

def cmd_hover(rest):
    if len(rest) < 2:
        die("\u7528\u6cd5: win hover <x> <y> [holdms] [--dry]")
    dry = "--dry" in rest; rest = [a for a in rest if a != "--dry"]
    ref, rest = extract_ref(rest)
    sw, sh = virtual_screen()
    c = resolve(rest[0], rest[1], sw, sh, ref)
    guard_on_screen(c[:2], "")
    hold = 700
    if len(rest) > 2 and _isnum(rest[2]):
        hold = int(float(rest[2]))
    if dry:
        print("dry: hover \u5168\u5c40 %s hold %dms" % (c[2], hold))
        return
    gate_user_presence("\u60ac\u505c\u8d70\u5168\u5c40\u6d41\u3002", alt="Chromium \u7cfb\u6539 cdp.js")
    start = win32api.GetCursorPos()
    hover_global(start, (c[0], c[1]), hold)
    print("hovered %s held %dms" % (c[2], hold))

def cmd_scroll(rest):
    if len(rest) < 3:
        die("\u7528\u6cd5: win scroll <x> <y> <dy> [dx] [steps]")
    sx, sy, dy = int(float(rest[0])), int(float(rest[1])), int(rest[2])
    dx = int(rest[3]) if len(rest) > 3 and _isnum(rest[3]) else 0
    steps = int(rest[4]) if len(rest) > 4 and _isnum(rest[4]) else 6
    gate_user_presence("\u6eda\u8f6e\u8d70\u5168\u5c40\u6d41\uff0c\u4f1a\u6eda\u5230\u4ed6\u6b63\u5728\u770b\u7684\u7a97\u53e3\u4e0a\u3002", alt="Chromium \u7cfb\u6539 cdp.js")
    scroll_global((sx, sy), dy, dx, steps)
    print("scrolled at (%d,%d) dy=%d dx=%d \u00d7%d" % (sx, sy, dy, dx, steps))

def cmd_type(rest):
    if len(rest) < 2:
        die("\u7528\u6cd5: win type <pid> <\u6587\u672c> [global]")
    dry = "--dry" in rest; rest = [a for a in rest if a != "--dry"]
    pid = int(rest[0])
    text = rest[1]
    global_ = len(rest) > 2 and rest[2] == "global"
    if dry:
        fg = win32gui.GetForegroundWindow()
        fpid = win32process.GetWindowThreadProcessId(fg)[1]
        print("dry: type %d \u5b57 -> pid %d %s" % (len(text), pid, "global(\u6253\u7ed9\u524d\u53f0)" if global_ else "postToPid(\u76f4\u6295\u8fdb\u7a0b)"))
        if global_:
            print("  \u95f8\u9884\u68c0: " + ("frontmost=pass" if fpid == pid else "frontmost=BLOCK(\u524d\u53f0 pid %d \u4e0d\u662f\u76ee\u6807)" % fpid) + "  " + presence_preview())
        else:
            print("  \u95f8\u9884\u68c0: postToPid \u4e0d\u78b0\u524d\u53f0\uff0c\u65e0\u95f8")
        return
    if global_:
        fg = win32gui.GetForegroundWindow()
        fpid = win32process.GetWindowThreadProcessId(fg)[1]
        if "--force" not in rest and fpid != pid:
            die("refused: frontmost \u524d\u53f0 pid %d \u4e0d\u662f\u76ee\u6807 pid %d\uff0cglobal \u4f1a\u628a\u5b57\u6253\u8fdb\u524d\u53f0\u90a3\u4e2a\u7a97\u53e3\u3002\n\u53bb\u6389 global \u8d70 postToPid\uff08\u76f4\u6295\u76ee\u6807\u8fdb\u7a0b\uff09\uff0c\u6216\u5148 win op \u6fc0\u6d3b\u76ee\u6807", 2)
        gate_user_presence("global \u4f1a\u628a\u5b57\u6253\u8fdb\u4ed6\u7684\u524d\u53f0\u7a97\u53e3\u3002", alt="\u53bb\u6389 global \u8d70 postToPid")
        if win32gui.GetForegroundWindow()!=fg or fpid!=pid:
            die("refused: 前台目标变化",2)
        type_unicode_global(text)
    else:
        t = win_info_for_pid(pid)
        if not t:
            die("refused: 没有匹配窗口",2)
        type_bg(t[0], text)
        print("typed %d chars -> pid %d postToPid\uff08\u8fd4\u56de\u503c\u4e0d\u4ee3\u8868\u751f\u6548\uff0c\u5fc5\u987b\u56de\u8bfb\uff09" % (len(text), pid))
        return
    print("typed %d chars -> pid %d global\uff08\u8fd4\u56de\u503c\u4e0d\u4ee3\u8868\u751f\u6548\uff0c\u5fc5\u987b\u56de\u8bfb\uff09" % (len(text), pid))

def win_info_for_pid(pid):
    for t in _enumerate():
        if t[1] == pid:
            return t
    return None

def cmd_key(rest):
    if len(rest) < 2:
        die("\u7528\u6cd5: win key <pid> <vkey> [ctrl+shift+alt+win]")
    dry = "--dry" in rest; rest = [a for a in rest if a != "--dry"]
    pid = int(rest[0])
    vk = int(rest[1])
    args = [s for s in rest[2:] if s != "--force"]
    if not (1 <= vk <= 254) or len(args) > 1:
        die("无效虚拟键或修饰键，请使用 key <pid> <vkey> [ctrl+shift+alt+win]")
    aliases = {"control":"ctrl", "option":"alt", "opt":"alt"}
    mods = []
    for token in (args[0].lower().split("+") if args else []):
        m = aliases.get(token, token)
        if m not in MODIFIERS:
            die(f"未知修饰键 {token!r}，未发送任何按键")
        if m not in mods:
            mods.append(m)
    suffix = "".join("+"+m for m in mods)
    fg = win32gui.GetForegroundWindow()
    fpid = win32process.GetWindowThreadProcessId(fg)[1] if fg else -1
    fname = win_info(fg)[2] if win_info(fg) else "?"
    if dry:
        print("dry: key %d%s \u4f1a\u843d\u5728\u524d\u53f0\u300c%s\u300d(pid %d)" % (vk, suffix, fname, fpid))
        print("  \u95f8\u9884\u68c0: frontmost=" + ("pass(\u524d\u53f0\u5c31\u662f\u76ee\u6807)" if fpid == pid else "BLOCK(\u76ee\u6807 pid %d \u4e0d\u5728\u524d\u53f0)" % pid) + "  " + presence_preview())
        return
    if "--force" not in rest and fpid != pid:
        die("refused: frontmost \u524d\u53f0\u662f\u300c%s\u300d(pid %d)\uff0c\u4e0d\u662f\u76ee\u6807 pid %d\u3002\u952e\u6309\u843d\u5728\u524d\u53f0\u7a97\u53e3\u4e0a\uff0c\u4f1a\u6253\u9519\u5730\u65b9\u3002\n\u5148 win op \u6fc0\u6d3b\u76ee\u6807\u518d\u6309\uff0c\u6216\u52a0 --force" % (fname, fpid, pid), 2)
    if "--force" not in rest and vk == 13 and is_shellish(win_info(fg) or (0, 0, "", "", 0, 0, 0, 0, "", False)):
        die("refused: \u524d\u53f0\u662f %s\uff08\u7ec8\u7aef/IDE \u7c7b\uff09\uff0c\u8fd9\u4e00\u4e0b\u56de\u8f66\u7b49\u4e8e\u6267\u884c\u547d\u4ee4\u3002\u786e\u8ba4\u8981\u6267\u884c\u52a0 --force" % fname, 2)
    gate_user_presence("\u952e\u6309\u4f1a\u843d\u5728\u4ed6\u7684\u524d\u53f0\u7a97\u53e3\u300c%s\u300d\u4e0a\u3002" % fname, alt="\u7b49\u4ed6\u505c\u624b")
    if win32gui.GetForegroundWindow() != fg or fpid != pid:
        die("refused: 前台目标变化，未发送按键", 2)
    key_global(vk, mods)
    print("key %d%s -> \u524d\u53f0 app\uff08pid %d \u4ec5\u56de\u663e\uff09" % (vk, suffix, pid))

def cmd_ax(rest):
    if not rest:
        die("\u7528\u6cd5: win ax <pid>")
    pid = int(rest[0])
    n1 = uia_count_editables(pid, False)
    time.sleep(0.4)
    n2 = uia_count_editables(pid, True)
    n = max(n1, n2)
    print("UIA \u53ef\u7528  windows=\uff08\u770b win windows\uff09  \u53ef\u7f16\u8f91\u63a7\u4ef6=%d%s" % (n, "\uff08\u4e24\u6b21\u5206\u522b %d/%d\uff09" % (n1, n2) if n1 != n2 else ""))
    print("\u2192 L1 \u6709\u5e0c\u671b\uff0c\u4f46\u5fc5\u987b win axset \u5b9e\u5199\u5e76\u622a\u56fe\u770b\u72b6\u6001\u6307\u793a\u5668\u624d\u7b97\u6570" if n >= 1 else "\u2192 L1 \u65e0\u671b\uff1aChromium \u7cfb\u8d70 CDP\uff0c\u5176\u5b83\u8d70 L2 \u5750\u6807")

def cmd_axset(rest):
    if len(rest) != 2:
        die("\u7528\u6cd5: win axset <pid> <\u6587\u672c>")
    pid, text = int(rest[0]), rest[1]
    ok, rb, note = uia_set_text(pid, text)
    if not ok:
        die("effect=unverifiable 未确认输入，请回读", 2)
    print("setValue %s\n\u2192 err \u548c\u8bfb\u56de\u90fd\u4e0d\u662f\u5224\u636e\u3002\u622a\u56fe\u770b\u53d1\u9001\u952e\u6709\u6ca1\u6709\u7531\u7070\u53d8\u4eae\uff1b\u6ca1\u53d8\u5c31\u662f app \u4e0d\u8ba4\u8fd9\u6b21\u8f93\u5165\uff0c\u6539 win op \u6216 CDP" % note)
# -*- coding: utf-8 -*-
# Part10: op —— 写操作默认入口（后台档 -> 借焦点档，阶梯 + 三道闸）

def cmd_op(rest):
    if len(rest) < 3:
        die("用法: win op <hwnd> <x y | eN@see.json> <文本> [@图] [shot 路径] [--bg|--fast] [--dry]")
    if re.match(r"^e\d+@", rest[1]):
        rest.insert(2, "0")
    if len(rest) < 4:
        die("缺少输入文本")
    hwnd, text = int(rest[0]), rest[3]
    original_coords = rest[1:3]
    flags = {"--dry","--force","--fast","--bg"}
    opts = rest[4:]
    dry, force, fast, bg_only = [k in opts for k in ("--dry","--force","--fast","--bg")]
    if fast and bg_only:
        die("不能同时指定 --bg 和 --fast")
    ref, rest = extract_ref([a for a in opts if a not in flags])
    rest = [str(hwnd)] + original_coords + [text] + rest
    sendXY = None; shot_path = None
    i = 4
    while i < len(rest):
        if rest[i] == "send" and i + 2 < len(rest):
            sendXY = (rest[i + 1], rest[i + 2]); i += 3
        elif rest[i] == "shot" and i + 1 < len(rest):
            shot_path = rest[i + 1]; i += 2
        else:
            die(f"未知或缺少参数的选项 {rest[i]}")
    t = win_info(hwnd)
    if not t:
        die("\u7a97\u53e3 %d \u4e0d\u5b58\u5728\u3002\u5148 win windows \u91cd\u53d6 id" % hwnd)
    c = checked_point(t, rest[1], rest[2], ref)
    sc = checked_point(t, *sendXY, ref) if sendXY else None
    plan = "--fast 明确借焦点" if fast else "后台单次投递，结果未知不重放"
    if dry:
        print("dry: op \u7a97\u53e3%d\uff08%s\uff09\u70b9\u51fb %s%s \u8f93\u5165%d\u5b57 on=%d" % (
            hwnd, t[2], c[2], "\uff0c\u53d1\u9001 %s" % sc[2] if sc else "\uff0c\u4e0d\u53d1\u9001", len(text), 1 if is_onscreen(hwnd) else 0))
        print("  \u7b56\u7565: %s   \u7528\u6237\u6b64\u523b\u7a7a\u95f2 %.1f \u79d2\uff08<%d \u79d2\u89c6\u4e3a\u4ed6\u5728\u573a\uff0c\u501f\u7126\u70b9\u6863\u4f1a\u5148\u7b49\uff09" % (plan, user_idle(), IDLE_NEED))
        g = "  \u95f8\u9884\u68c0: \u7ec8\u7aefsend=" + ("BLOCK(%s \u662f\u7ec8\u7aef/IDE \u7c7b\uff0c\u6309\u53d1\u9001\u7b49\u4e8e\u6267\u884c\u547d\u4ee4\uff0c\u9700 --force)" % t[2] if (is_shellish(t) and sc) else "pass")
        g += "  " + lock_preview() + "  " + presence_preview()
        print(g)
        if force:
            print("  仍会检查目标身份和前台状态")
        return
    # \u95f8\u4e00\uff1a\u7ec8\u7aef/IDE \u7c7b\u7a97\u53e3\u6309\u300c\u53d1\u9001\u300d\u7b49\u4e8e\u6267\u884c\u547d\u4ee4
    if is_shellish(t) and sc and not force:
        die("refused: %s \u662f\u7ec8\u7aef/IDE \u7c7b\u7a97\u53e3\uff0c\u70b9\u53d1\u9001\u7b49\u4e8e\u6267\u884c\u547d\u4ee4\u3002\u53ea\u586b\u4e0d\u53d1\u5c31\u53bb\u6389 send\uff1b\u786e\u8ba4\u8981\u6267\u884c\u52a0 --force" % t[2], 2)

    check_target(t)
    if shot_path:
        path = Path(shot_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            die("截图路径是目录，未执行")
        with tempfile.TemporaryFile(dir=path.parent):
            pass
    with tempfile.TemporaryDirectory() as td:
        before = os.path.join(td, "before.png")
        after = shot_path or os.path.join(td, "after.png")
        baseline = capture_window(hwnd, before) and not looks_blank(before)
        if fast:
            with focus_session(hwnd, "前台操作"):
                def point(point):
                    check_target(t)
                    gp = (t[4]+point[0], t[5]+point[1])
                    top = top_window_at(*gp)
                    if not top or top[0] != hwnd or win32gui.GetForegroundWindow() != hwnd:
                        die("refused: 目标被遮挡或焦点变化" + overlay_hint(top), 2)
                    click_global(gp)
                point(c)
                if text:
                    if win32gui.GetForegroundWindow() != hwnd:
                        die("refused: 焦点变化，停止输入", 2)
                    type_unicode_global(text)
                if sc:
                    point(sc)
        else:
            check_target(t)
            target = click_bg(hwnd, c[0], c[1])
            if text:
                time.sleep(.12)
                check_target(t)
                type_bg(hwnd, text, target)
            if sc:
                check_target(t)
                click_bg(hwnd, sc[0], sc[1])
        print("delivered_unverified 已投递一次，请核实应用状态。", flush=True)
        time.sleep(.3)
        if not capture_window(hwnd, after) or looks_blank(after) or not baseline:
            die("effect=unverifiable 缺少有效截图，停止并回读", 2)
        report = diff_report(before, after, c[0]/t[6], c[1]/t[7])
        print(report)
        if "effect=confirmed" not in report:
            die("变化不足以确认结果，停止并回读", 2)
        print("像素变化仅作辅助，需回读业务结果。")

def restore_prev(prev, already_front, hwnd):
    if already_front:
        return
    try:
        if prev and win32gui.IsWindow(prev):
            win32gui.SetForegroundWindow(prev)
    except Exception:
        pass
    time.sleep(0.1)
# -*- coding: utf-8 -*-
# Part11: open 命令（按名称解析应用 + CDP 端口启动）+ 主分发

APP_PATHS = [
    r"C:\Program Files", r"C:\Program Files (x86)",
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Microsoft VS Code"),
]

def find_exe(name):
    """按名称解析应用路径。name 可带 .exe；返回 (path, 说明)。"""
    if not name.lower().endswith(".exe"):
        name += ".exe"
    # 1) 直接路径
    if os.path.isfile(name):
        return (os.path.abspath(name), "\u76f4\u63a5\u8def\u5f84")
    # 2) 注册表 App Paths
    import winreg
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            k = winreg.OpenKey(root, r"Software\Microsoft\Windows\CurrentVersion\App Paths\%s" % name)
            val, _ = winreg.QueryValueEx(k, "")
            winreg.CloseKey(k)
            if val and os.path.isfile(val):
                return (val, "\u6ce8\u518c\u8868 App Paths")
        except Exception:
            pass
    # 3) 常用安装目录递归搜（按可执行名精确匹配）
    for base in APP_PATHS:
        if not base or not os.path.isdir(base):
            continue
        for root, dirs, files in os.walk(base):
            if "node_modules" in root or ".git" in root:
                continue
            if name.lower() in (f.lower() for f in files):
                return (os.path.join(root, name), "\u5b89\u88c5\u76ee\u5f55\u641c\u7d22")
            if len(root) - len(base) > 60:
                dirs[:] = []
    # 4) 运行中的进程反查
    try:
        ps = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15).stdout
        for line in ps.splitlines():
            if name.lower() in line.lower():
                pid = line.split('","')[1].strip('"')
                try:
                    from ctypes import wintypes as _wt
                    h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
                    buf = ctypes.create_unicode_buffer(512)
                    sz = ctypes.c_ulong(512)
                    if kernel32.QueryFullProcessImageNameW(h.handle, 0, buf, ctypes.byref(sz)):
                        return (buf.value, "\u8fd0\u884c\u4e2d\u8fdb\u7a0b\u53cd\u67e5")
                except Exception:
                    pass
    except Exception:
        pass
    return (None, "")

def _file_version(path):
    try:
        info = win32api.GetFileVersionInfo(path, "\\")
        ms, ls = info["FileVersionMS"], info["FileVersionLS"]
        return "%d.%d.%d.%d" % (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception:
        return "\u672a\u77e5"

def cmd_open(rest):
    relaunch = "--relaunch" in rest; rest = [a for a in rest if a != "--relaunch"]
    dry = "--dry" in rest; rest = [a for a in rest if a != "--dry"]
    cdp_port = None
    if "--cdp" in rest:
        i = rest.index("--cdp")
        if i + 1 < len(rest):
            cdp_port = rest[i + 1]
            rest = rest[:i] + rest[i + 2:]
    if not rest:
        die("\u7528\u6cd5: win open <\u540d\u79f0|\u8def\u5f84> [--cdp \u7aef\u53e3] [--relaunch] [--dry]")
    name = rest[0]
    if os.path.isfile(name) and (name.lower().endswith(".exe") or "." not in os.path.basename(name)):
        path = os.path.abspath(name)
        how = "\u76f4\u63a5\u8def\u5f84"
    else:
        path, how = find_exe(name)
    if not path:
        die("\u627e\u4e0d\u5230\u5e94\u7528\u300c%s\u300d\u3002\u8bd5\u7ed9 .exe \u7684\u5b8c\u6574\u8def\u5f84\uff0c\u6216\u5148\u542f\u52a8\u5b83\u518d\u7528\u8fdb\u7a0b\u540d" % name)
    ver = _file_version(path)
    print("app: %s  v%s  (\u6765\u6e90: %s)" % (path, ver, how))
    # 是否已在运行
    running_pid = None
    try:
        ps = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15).stdout
        base = os.path.basename(path).lower()
        for line in ps.splitlines():
            if line.lower().startswith('"%s"' % base):
                running_pid = int(line.split('","')[1].strip('"'))
                break
    except Exception:
        pass
    print("\u8fd0\u884c\u4e2d=%s" % ("\u662f(pid %d)" % running_pid if running_pid else "\u5426"))
    def cdp_alive(port):
        try:
            r = subprocess.run(["curl", "-s", "--noproxy", "*", "-m", "2", "http://127.0.0.1:%s/json/version" % port],
                               capture_output=True, text=True, timeout=5).stdout
            return "webSocketDebuggerUrl" in r
        except Exception:
            return False
    if cdp_port:
        if cdp_alive(cdp_port):
            print("CDP: \u7aef\u53e3 %s \u5df2\u901a \u2705  \u4e0b\u4e00\u6b65: node cdp.js %s list" % (cdp_port, cdp_port))
            return
        if running_pid:
            if not relaunch:
                die("CDP \u672a\u5f00\u800c app \u6b63\u5728\u8fd0\u884c\u3002\u5e26\u7aef\u53e3\u5fc5\u987b\u91cd\u542f\u5b83\uff08\u4f1a\u5173\u6389\u5f53\u524d\u7a97\u53e3\uff09\uff1a\u786e\u8ba4\u540e\u52a0 --relaunch \u91cd\u8dd1\uff0c\u6216\u8ba9\u7528\u6237\u81ea\u5df1\u9000\u51fa\u540e\u518d\u8dd1\u672c\u547d\u4ee4", 2)
            if dry:
                print("dry: \u5c06\u9000\u51fa pid %d \u5e76\u4ee5 --remote-debugging-port=%s \u91cd\u542f" % (running_pid, cdp_port))
                return
            subprocess.run(["taskkill", "/pid", str(running_pid), "/f"], capture_output=True, timeout=10)
            time.sleep(2.0)
        if dry:
            print("dry: \u542f\u52a8 %s --remote-debugging-port=%s" % (path, cdp_port))
            return
        subprocess.Popen([path, "--remote-debugging-port=%s" % cdp_port], cwd=os.path.dirname(path))
        for _ in range(40):
            if cdp_alive(cdp_port):
                print("CDP: \u7aef\u53e3 %s \u5df2\u901a \u2705\uff08\u542f\u52a8\u540e\u7b49\u4e86\u7ea6 %ds\uff09  \u4e0b\u4e00\u6b65: node cdp.js %s list" % (cdp_port, _, cdp_port))
                return
            time.sleep(0.5)
        die("\u542f\u52a8\u4e86\u4f46 20 \u79d2\u5185 %s/json/version \u6ca1\u5e94\u7b54\u3002\u53ef\u80fd\u4e0d\u662f Chromium \u7cfb\uff0c\u6216\u7aef\u53e3\u88ab\u5360\uff08\u6362\u4e00\u4e2a >1024 \u7684\uff09" % cdp_port, 2)
    if dry:
        print("dry: \u542f\u52a8 %s" % path)
        return
    subprocess.Popen([path], cwd=os.path.dirname(path))
    print("\u5df2\u542f\u52a8 %s\uff08app \u4f1a\u5230\u524d\u53f0\uff1b\u53ea\u8bfb\u63a2\u6d4b\u8bf7\u7528 probe.py\uff0c\u4e0d\u9700\u8981\u542f\u52a8\uff09" % name)

# ---------------------------------------------------------------------------
# 主分发
# ---------------------------------------------------------------------------
COMMANDS = {
    "windows": cmd_windows, "shot": cmd_shot, "shotfg": cmd_shotfg, "see": cmd_see,
    "idle": cmd_idle, "frontmost": cmd_frontmost, "hud": cmd_hud,
    "clickin": lambda r: cmd_clickin(r, False), "hoverin": lambda r: cmd_clickin(r, True),
    "click": cmd_click, "hover": cmd_hover, "scroll": cmd_scroll,
    "type": cmd_type, "key": cmd_key, "ax": cmd_ax, "axset": cmd_axset,
    "op": cmd_op, "open": cmd_open,
}

def cmd_probe(rest):
    cdp = "--cdp" in rest
    args = [arg for arg in rest if arg != "--cdp"]
    if len(args) != 1:
        die("用法: win probe <hwnd|进程名|exe路径> [--cdp]")
    target = args[0]
    key = Path(target).stem.casefold() if target.lower().endswith(".exe") else target.casefold()
    if target.isdecimal():
        t = win_info(int(target))
        if not t:
            die("refused: 窗口不存在", 2)
        wins = [t]
    else:
        wins = [w for w in _enumerate() if w[2].casefold()==key]
        if os.path.dirname(target):
            wins = [w for w in wins if os.path.normcase(_exe_path(w[1]) or "")==os.path.normcase(os.path.abspath(target))]
    if not wins and not Path(target).is_file():
        die("找不到匹配的运行窗口。未启动应用，可指定 exe 完整路径。", 2)
    records = Path(__file__).resolve().parents[1]/"references"/"windows-apps.json"
    archive = json.loads(records.read_text(encoding="utf-8-sig")) if records.exists() else {}
    rows = []
    for t in wins or [None]:
        exe = _exe_path(t[1]) if t else os.path.abspath(target)
        version = _file_version(exe) if exe else "未知"
        previous = archive.get(Path(exe).name.casefold()) if exe else None
        state = "unrecorded" if not previous else ("unknown" if version=="未知" else
                "matches" if previous==version else "changed")
        rows.append(dict(hwnd=t[0] if t else None,pid=t[1] if t else None,
            exe=exe,version=version,recorded=previous,profile=state,
            visible=bool(t and t[9]),chromium_hint=is_chromium_family(t[1]) if t else None,
            cdp=live_cdp_port(t[1]) if t and cdp else "unchecked"))
    print(json.dumps(dict(windows=rows,select_hwnd=len(rows)>1,
        agent_desktop=bool(desktop_cmd()), next_step="按 hwnd 重新取快照。版本变化时废弃旧坐标，复测操作。"),
        ensure_ascii=False))


def desktop_cmd():
    # Prefer the native npm binary. Never pass user input through a shell.
    arch = "arm64" if platform.machine().lower()=="arm64" else "x64"
    local = Path(os.environ["LOCALAPPDATA"])/"huashu-win-use"/"node_modules"/"agent-desktop"/"bin"/f"agent-desktop-win32-{arch}.exe"
    if local.is_file():
        return str(local)
    exe = shutil.which("agent-desktop.exe")
    shim = shutil.which("agent-desktop.cmd")
    if not exe and shim:
        arch = "arm64" if platform.machine().lower()=="arm64" else "x64"
        binary = Path(shim).parent/"node_modules"/"agent-desktop"/"bin"/f"agent-desktop-win32-{arch}.exe"
        if binary.is_file():
            exe = str(binary)
    return exe


def cmd_ref(rest):
    usage = "ref <hwnd> <click|get|is|type|set-value|toggle|select|scroll> <@snapshot:eN> [值或属性]"
    if len(rest) not in (3,4) or not re.fullmatch(r"@[A-Za-z0-9_-]+:e[0-9]+",rest[2]):
        die(usage)
    hwnd, verb, ref = int(rest[0]), rest[1], rest[2]
    if verb not in ("click","get","is","type","set-value","toggle","select","scroll"):
        die(usage)
    extra = rest[3:]
    if verb=="get":
        if extra and extra[0] not in ("value","text","title","bounds","role","states"):
            die(usage)
        if extra:
            extra = ["--property", extra[0]]
    elif verb=="is":
        if len(extra)!=1 or extra[0] not in ("visible","enabled","checked","focused","expanded","selected"):
            die(usage)
        extra = ["--property",extra[0]]
    elif verb=="scroll":
        if len(extra)!=1 or extra[0] not in ("up","down","left","right"):
            die(usage)
        extra = ["--direction",extra[0]]
    elif verb in ("set-value","type","select"):
        if not extra or extra[0].startswith("-"):
            die(usage)
    elif extra:
        die(usage)
    t = win_info(hwnd)
    exe = desktop_cmd()
    if not exe or not t:
        die("refused: 请重新获取窗口和快照",2)
    check_target(t)
    try:
        proc = subprocess.run([exe,verb,ref,*extra,"--session",f"huashu-{t[1]}-{hwnd}"],
                              capture_output=True,encoding="utf-8",timeout=8)
        res = json.loads(proc.stdout)
    except (OSError,ValueError,subprocess.TimeoutExpired):
        die("effect=unverifiable 结果未知，回读状态，勿直接重试",2)
    print(json.dumps(res,ensure_ascii=False))
    if proc.returncode or not res.get("ok"):
        raise SystemExit(2)


def cmd_snapshot(rest):
    if len(rest)!=1:
        die("用法: win snapshot <hwnd>")
    hwnd = int(rest[0])
    t = win_info(hwnd)
    if not t:
        die("refused: 窗口不存在",2)
    check_target(t)
    exe = desktop_cmd()
    reason = "not_installed"
    if exe:
        scope = f"huashu-{t[1]}-{hwnd}"
        wid = f"w-{hwnd}"
        try:
            p = subprocess.run([exe,"snapshot","--window-id",wid,"-i","--compact","--session",scope],
                capture_output=True,encoding="utf-8",timeout=6)
            res = json.loads(p.stdout)
            data = res.get("data") or {}
            if res.get("ok") and data.get("window",{}).get("id") != wid:
                die("refused: 快照不属于目标窗口",2)
            if res.get("ok") and data.get("ref_count",0)>0:
                check_target(t)
                print(json.dumps(dict(engine="agent-desktop",session=scope,receipt=receipt(t),**data),ensure_ascii=False))
                return
            reason = (res.get("error") or {}).get("code","no_refs")
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            reason = type(exc).__name__
    elems = uia_elements(t[1],win_hwnd=hwnd)
    check_target(t)
    print(json.dumps(dict(engine="UIA" if elems else "visual",fallback_reason=reason,
        receipt=receipt(t), elements=elems, next_step=f"see {hwnd}"),ensure_ascii=False))


def cmd_version(rest):
    if rest:
        die("用法: win version")
    meta=(Path(__file__).resolve().parents[1]/"SKILL.md").read_text(encoding="utf-8")
    version=re.search(r'^  version: "([0-9.]+)"',meta,re.M).group(1)
    baseline=re.search(r'^  upstream_version: "([0-9.]+)"',meta,re.M).group(1)
    print(json.dumps(dict(skill="huashu-win-use",version=version,mac_baseline=baseline,
                          agent_desktop=bool(desktop_cmd()),platform=sys.platform)))

def cmd_update(rest):
    if rest:
        die("用法: win check-update")
    meta = (Path(__file__).resolve().parents[1]/"SKILL.md").read_text(encoding="utf-8")
    current = re.search(r'upstream_version: "([0-9.]+)"',meta).group(1)
    url = "https://github.com/alchaincyf/huashu-mac-use.git"
    p = subprocess.run(["git","ls-remote","--tags","--refs",url,"v*"],
        capture_output=True, text=True,timeout=20, env={**os.environ,"GIT_TERMINAL_PROMPT":"0"})
    versions = re.findall(r"refs/tags/v(\d+\.\d+\.\d+)$",p.stdout,re.M)
    if p.returncode or not versions:
        die("未能核对上游标签，未做更改",2)
    key = lambda s: tuple(map(int,s.split(".")))
    latest = max(versions,key=key)
    print(f"Mac baseline={current} latest={latest} review_needed={key(latest)>key(current)}")


COMMANDS.update({"version":cmd_version, "ref":cmd_ref, "probe":cmd_probe, "snapshot":cmd_snapshot, "check-update":cmd_update})
def main():
    args = sys.argv
    if len(args) < 2 or args[1] in ("-h", "--help", "help"):
        print(USAGE)
        return
    cmd = args[1]
    rest = list(args[2:])
    if cmd not in COMMANDS:
        die("\u672a\u77e5\u547d\u4ee4: %s\n%s" % (cmd, USAGE))
    if "--dry" in rest and cmd not in {"clickin","hoverin","click","hover","type","key","op","open"}:
        die('refused: 此命令不支持 --dry，未执行', 2)
    COMMANDS[cmd](rest)

if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        sys.exit(1)

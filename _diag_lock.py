"""临时诊断：用 Restart Manager 找出锁定指定文件的进程。用完即删。"""
import ctypes
from ctypes import wintypes, byref, c_uint, c_ulong, c_wchar, Structure

TARGETS = [
    r"E:\mayuh\AI\shuohao-studio-next\output\run-1793416215\input.txt",
    r"E:\mayuh\AI\shuohao-studio-next\webapp\.jobs\4a37ae78.json",
]


class GUID(Structure):
    _fields_ = [("Data1", c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class RM_UNIQUE_PROCESS(Structure):
    _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]


class RM_PROCESS_INFO(Structure):
    _fields_ = [("Process", RM_UNIQUE_PROCESS),
                ("strAppName", c_wchar * 256),
                ("strServiceShortName", c_wchar * 64),
                ("ApplicationType", c_uint), ("AppStatus", c_ulong),
                ("TSSessionId", c_ulong), ("bRestartable", wintypes.BOOL)]


rstrtmgr = ctypes.WinDLL("rstrtmgr")
psapi = ctypes.WinDLL("psapi")
kernel32 = ctypes.WinDLL("kernel32")

for path in TARGETS:
    print("===", path)
    files = (wintypes.LPCWSTR * 1)(path)
    session = wintypes.DWORD()
    key = (GUID * 1)()
    res = rstrtmgr.RmStartSession(byref(session), 0, key)
    if res != 0:
        print("  RmStartSession failed", res)
        continue
    try:
        res = rstrtmgr.RmRegisterResources(session, 1, files, 0, None, 0, None)
        if res != 0:
            print("  RmRegisterResources failed", res)
            continue
        n = c_uint(0)
        info = (RM_PROCESS_INFO * 10)()
        reboot = c_uint(0)
        res = rstrtmgr.RmGetList(session, byref(n), byref(n), info, byref(reboot))
        if res != 0:
            print("  RmGetList failed", res)
            continue
        if n.value == 0:
            print("  no locking process found")
        for i in range(n.value):
            pid = info[i].Process.dwProcessId
            print("  PID", pid, "->", "".join(info[i].strAppName))
            h = kernel32.OpenProcess(0x1000, False, pid)
            if h:
                buf = ctypes.create_unicode_buffer(512)
                sz = wintypes.DWORD(512)
                if psapi.GetModuleFileNameExW(h, None, buf, sz):
                    print("     path:", buf.value)
                kernel32.CloseHandle(h)
    finally:
        rstrtmgr.RmEndSession(session)

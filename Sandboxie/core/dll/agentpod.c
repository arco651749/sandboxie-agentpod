/*
 * AgentPod Core Module for Sandboxie-Plus (SbieDll.dll) - ABI v2 Hardened
 *
 * Provides per-sandbox:
 *   1. Virtual Monitor / Logical Tile Window Confinement (read-only _Cfg plane)
 *   2. Per-Pod Virtual Mouse, Keyboard, Focus & Capture State Machine (atomic _State plane)
 *   3. Per-Pod Isolated Virtual Clipboard (Named Mutex, local-copy TOCTOU-free, clip_seq cache)
 *
 * Opt-in per sandbox via Sandboxie.ini:
 *   AgentPod=y
 *   OpenClipboard=n
 *   AgentPodRect=3200,-1000,1280,720          (optional fallback if Daemon is not running)
 *   AgentPodHideTaskbar=n                     (optional)
 *   OpenIpcPath=*\BaseNamedObjects*\SbieAgentPod_<BoxName>_Cfg
 *   OpenIpcPath=*\BaseNamedObjects*\SbieAgentPod_<BoxName>_State
 *   OpenIpcPath=*\BaseNamedObjects*\SbieAgentPod_<BoxName>_ClipMtx
 */

#include "dll.h"
#include "gui_p.h"
#include "agentpod_shm.h"
#include <intrin.h>

/* Externs defined in gui.c (not all listed in gui_p.h) */
extern P_SetWindowPos  __sys_SetWindowPos;
extern P_GetWindowLong __sys_GetWindowLongW;
extern P_ShowWindow    __sys_ShowWindow;
extern P_GetFocus      __sys_GetFocus;

/*---------------------------------------------------------------------------
 * Function Pointer Typedefs for User32 APIs hooked by AgentPod
 *---------------------------------------------------------------------------*/

typedef BOOL     (WINAPI *P_AP_ShowWindow)(HWND hWnd, int nCmdShow);
typedef BOOL     (WINAPI *P_AP_SetWindowPlacement)(HWND hWnd, const WINDOWPLACEMENT *lpwndpl);
typedef HDWP     (WINAPI *P_AP_DeferWindowPos)(
    HDWP hWinPosInfo, HWND hWnd, HWND hWndInsertAfter,
    int x, int y, int cx, int cy, UINT uFlags);
typedef BOOL     (WINAPI *P_AP_GetCursorPos)(LPPOINT lpPoint);
typedef BOOL     (WINAPI *P_AP_GetPhysicalCursorPos)(LPPOINT lpPoint);
typedef DWORD    (WINAPI *P_AP_GetMessagePos)(void);
typedef BOOL     (WINAPI *P_AP_GetMessageA)(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax);
typedef BOOL     (WINAPI *P_AP_GetMessageW)(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax);
typedef BOOL     (WINAPI *P_AP_PeekMessageA)(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax, UINT wRemoveMsg);
typedef BOOL     (WINAPI *P_AP_PeekMessageW)(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax, UINT wRemoveMsg);
typedef BOOL     (WINAPI *P_AP_TrackMouseEvent)(LPTRACKMOUSEEVENT lpEventTrack);
typedef BOOL     (WINAPI *P_AP_GetClipCursor)(LPRECT lpRect);
typedef SHORT    (WINAPI *P_AP_GetKeyState)(int nVirtKey);
typedef SHORT    (WINAPI *P_AP_GetAsyncKeyState)(int vKey);
typedef BOOL     (WINAPI *P_AP_GetKeyboardState)(PBYTE lpKeyState);
typedef VOID     (WINAPI *P_AP_keybd_event)(BYTE bVk, BYTE bScan, DWORD dwFlags, ULONG_PTR dwExtraInfo);
typedef VOID     (WINAPI *P_AP_mouse_event)(DWORD dwFlags, DWORD dx, DWORD dy, DWORD dwData, ULONG_PTR dwExtraInfo);
typedef HWND     (WINAPI *P_AP_GetForegroundWindow)(void);
typedef HWND     (WINAPI *P_AP_GetActiveWindow)(void);
typedef HWND     (WINAPI *P_AP_GetFocus)(void);
typedef HWND     (WINAPI *P_AP_SetFocus)(HWND hWnd);
typedef HWND     (WINAPI *P_AP_SetCapture)(HWND hWnd);
typedef HWND     (WINAPI *P_AP_GetCapture)(void);
typedef BOOL     (WINAPI *P_AP_ReleaseCapture)(void);
typedef HMONITOR (WINAPI *P_AP_MonitorFromPoint)(POINT pt, DWORD dwFlags);
typedef HMONITOR (WINAPI *P_AP_MonitorFromRect)(LPCRECT lprc, DWORD dwFlags);
typedef BOOL     (WINAPI *P_AP_EnumDisplayMonitors)(
    HDC hdc, LPCRECT lprcClip, MONITORENUMPROC lpfnEnum, LPARAM dwData);
typedef BOOL     (WINAPI *P_AP_GetMonitorInfoA)(HMONITOR hMonitor, LPMONITORINFO lpmi);
typedef BOOL     (WINAPI *P_AP_GetMonitorInfoW)(HMONITOR hMonitor, LPMONITORINFO lpmi);
typedef BOOL     (WINAPI *P_AP_SystemParametersInfoA)(UINT uiAction, UINT uiParam, PVOID pvParam, UINT fWinIni);
typedef BOOL     (WINAPI *P_AP_SystemParametersInfoW)(UINT uiAction, UINT uiParam, PVOID pvParam, UINT fWinIni);
typedef BOOL     (WINAPI *P_AP_IsClipboardFormatAvailable)(UINT format);
typedef DWORD    (WINAPI *P_AP_GetClipboardSequenceNumber)(void);
typedef HWND     (WINAPI *P_AP_GetOpenClipboardWindow)(void);
typedef HWND     (WINAPI *P_AP_GetClipboardOwner)(void);
typedef UINT     (WINAPI *P_AP_EnumClipboardFormats)(UINT format);
typedef HANDLE   (WINAPI *P_AP_GetThreadDpiAwarenessContext)(void);
typedef int      (WINAPI *P_AP_GetAwarenessFromDpiAwarenessContext)(HANDLE value);
typedef HANDLE   (WINAPI *P_AP_SetThreadDpiAwarenessContext)(HANDLE dpiContext);

/*---------------------------------------------------------------------------
 * Trampolines (original User32 functions)
 *---------------------------------------------------------------------------*/

static P_AP_ShowWindow                  __ap_ShowWindow                  = NULL;
static P_AP_SetWindowPlacement          __ap_SetWindowPlacement          = NULL;
static P_AP_DeferWindowPos              __ap_DeferWindowPos              = NULL;
static P_AP_GetCursorPos                __ap_GetCursorPos                = NULL;
static P_AP_GetPhysicalCursorPos        __ap_GetPhysicalCursorPos        = NULL;
static P_AP_GetMessagePos               __ap_GetMessagePos               = NULL;
static P_AP_GetMessageA                 __ap_GetMessageA                 = NULL;
static P_AP_GetMessageW                 __ap_GetMessageW                 = NULL;
static P_AP_PeekMessageA                __ap_PeekMessageA                = NULL;
static P_AP_PeekMessageW                __ap_PeekMessageW                = NULL;
static P_AP_TrackMouseEvent             __ap_TrackMouseEvent             = NULL;
static P_AP_GetClipCursor               __ap_GetClipCursor               = NULL;
static P_AP_GetKeyState                 __ap_GetKeyState                 = NULL;
static P_AP_GetAsyncKeyState            __ap_GetAsyncKeyState            = NULL;
static P_AP_GetKeyboardState            __ap_GetKeyboardState            = NULL;
static P_AP_keybd_event                 __ap_keybd_event                 = NULL;
static P_AP_mouse_event                 __ap_mouse_event                 = NULL;
static P_AP_GetForegroundWindow         __ap_GetForegroundWindow         = NULL;
static P_AP_GetActiveWindow             __ap_GetActiveWindow             = NULL;
static P_AP_GetFocus                    __ap_GetFocus                    = NULL;
static P_AP_SetFocus                    __ap_SetFocus                    = NULL;
static P_AP_SetCapture                  __ap_SetCapture                  = NULL;
static P_AP_GetCapture                  __ap_GetCapture                  = NULL;
static P_AP_ReleaseCapture              __ap_ReleaseCapture              = NULL;
static P_AP_MonitorFromPoint            __ap_MonitorFromPoint            = NULL;
static P_AP_MonitorFromRect             __ap_MonitorFromRect             = NULL;
static P_AP_EnumDisplayMonitors         __ap_EnumDisplayMonitors         = NULL;
static P_AP_GetMonitorInfoA             __ap_GetMonitorInfoA             = NULL;
static P_AP_GetMonitorInfoW             __ap_GetMonitorInfoW             = NULL;
static P_AP_SystemParametersInfoA       __ap_SystemParametersInfoA       = NULL;
static P_AP_SystemParametersInfoW       __ap_SystemParametersInfoW       = NULL;
static P_AP_IsClipboardFormatAvailable  __ap_IsClipboardFormatAvailable  = NULL;
static P_AP_GetClipboardSequenceNumber  __ap_GetClipboardSequenceNumber  = NULL;
static P_AP_GetOpenClipboardWindow      __ap_GetOpenClipboardWindow      = NULL;
static P_AP_GetClipboardOwner           __ap_GetClipboardOwner           = NULL;
static P_AP_EnumClipboardFormats        __ap_EnumClipboardFormats        = NULL;
static P_AP_GetThreadDpiAwarenessContext        __ap_GetThreadDpiAwarenessContext        = NULL;
static P_AP_GetAwarenessFromDpiAwarenessContext __ap_GetAwarenessFromDpiAwarenessContext = NULL;
static P_AP_SetThreadDpiAwarenessContext        __ap_SetThreadDpiAwarenessContext        = NULL;

/*---------------------------------------------------------------------------
 * Module State
 *---------------------------------------------------------------------------*/

static volatile LONG       g_AgentPod_InitOnce        = 0;
static volatile LONG       g_AgentPod_Enabled         = 0;
static BOOLEAN             g_AgentPod_HideTaskbar     = FALSE;

/* Split SHM views: _Cfg is strictly read-only in sandbox; _State is RW */
static HANDLE              g_AgentPod_CfgHandle       = NULL;
static const AGENTPOD_CFG *g_AgentPod_Cfg             = NULL;
static AGENTPOD_CFG        g_AgentPod_LocalCfg        = { 0 };

static HANDLE              g_AgentPod_StateHandle     = NULL;
static AGENTPOD_STATE     *g_AgentPod_State           = NULL;
static HANDLE              g_AgentPod_ClipMutex       = NULL;

static RECT                g_AgentPod_IniRect         = { 0, 0, 0, 0 };
static BOOLEAN             g_AgentPod_HasIniRect      = FALSE;

/* Process-local clipboard state & UAF-safe HGLOBAL cache */
static CRITICAL_SECTION    g_AgentPod_ClipCs;
static BOOLEAN             g_AgentPod_ClipCsInit      = FALSE;
static BOOLEAN             g_AgentPod_ClipOpen        = FALSE;
static HWND                g_AgentPod_ClipOpenHwnd    = NULL;
static DWORD               g_AgentPod_ClipOpenTid     = 0;

/* Deferred OLE delayed-rendering state (avoids synchronous SendMessage deadlock) */
static UINT                g_AgentPod_DelayedFormat   = 0;
static HWND                g_AgentPod_DelayedOwner    = NULL;
static volatile LONG       g_AgentPod_InRenderFormat  = 0;

#define AP_CLIP_CACHE_SLOTS 16
typedef struct _AP_CLIP_CACHE_ENTRY {
    ULONG   clip_seq;
    UINT    format;
    HGLOBAL hMem;
} AP_CLIP_CACHE_ENTRY;

static AP_CLIP_CACHE_ENTRY g_AgentPod_ClipCache[AP_CLIP_CACHE_SLOTS] = { 0 };

#define AP_CLIP_OWNED_SLOTS 32
static HGLOBAL             g_AgentPod_OwnedHandles[AP_CLIP_OWNED_SLOTS] = { 0 };

/* Re-entrancy guard for synthetic SetFocus notifications (Win32 TLS, no CRT _tls_index) */
static DWORD               g_AgentPod_FocusTlsIdx     = TLS_OUT_OF_INDEXES;

/*---------------------------------------------------------------------------
 * Atomic & Seqlock Helpers (Win32 & x64 safe)
 *---------------------------------------------------------------------------*/

static __inline ULONG AgentPod_ReadU32(const volatile ULONG *p)
{
    /* Pure read-only atomic load: NEVER use InterlockedCompareExchange (LOCK CMPXCHG)
     * here because x86/x64 LOCK CMPXCHG always performs a write cycle and faults
     * with 0xC0000005 on PAGE_READONLY (_Cfg) mappings! */
    ULONG v = *p;
    _ReadBarrier();
    return v;
}

static __inline LONG AgentPod_ReadI32(const volatile LONG *p)
{
    LONG v = *p;
    _ReadBarrier();
    return v;
}

static __inline HWND AgentPod_ReadHwnd(const volatile ULONG64 *p)
{
#ifdef _WIN64
    ULONG64 v = *p;
    _ReadBarrier();
    return (HWND)(ULONG_PTR)v;
#else
    LONG64 v = InterlockedCompareExchange64((volatile LONG64 *)p, 0, 0);
    return (HWND)(ULONG_PTR)(ULONG64)v;
#endif
}

static __inline void AgentPod_WriteHwnd(volatile ULONG64 *p, HWND h)
{
    InterlockedExchange64((volatile LONG64 *)p, (LONG64)(ULONG_PTR)h);
}

static __inline BOOLEAN AgentPod_IsLiveHandle(void)
{
    return (InterlockedCompareExchange(&g_AgentPod_Enabled, 0, 0) != 0 &&
            g_AgentPod_Cfg != NULL &&
            g_AgentPod_State != NULL) ? TRUE : FALSE;
}

/*---------------------------------------------------------------------------
 * Internal Helpers
 *---------------------------------------------------------------------------*/

static const WCHAR *AgentPod_ParseInt(const WCHAR *p, LONG *outVal)
{
    LONG sign = 1;
    LONG val = 0;
    BOOLEAN hasDigit = FALSE;

    while (*p == L' ' || *p == L'\t' || *p == L',')
        ++p;

    if (*p == L'-') {
        sign = -1;
        ++p;
    } else if (*p == L'+') {
        ++p;
    }

    while (*p >= L'0' && *p <= L'9') {
        hasDigit = TRUE;
        val = val * 10 + (*p - L'0');
        ++p;
    }

    if (!hasDigit)
        return NULL;

    *outVal = val * sign;
    return p;
}

static BOOLEAN AgentPod_ParseIniRect(const WCHAR *str, RECT *outRect)
{
    LONG x = 0, y = 0, w = 0, h = 0;
    const WCHAR *p = str;

    p = AgentPod_ParseInt(p, &x);
    if (!p) return FALSE;
    p = AgentPod_ParseInt(p, &y);
    if (!p) return FALSE;
    p = AgentPod_ParseInt(p, &w);
    if (!p) return FALSE;
    p = AgentPod_ParseInt(p, &h);
    if (!p) return FALSE;

    if (w <= 64 || h <= 64)
        return FALSE;

    outRect->left   = x;
    outRect->top    = y;
    outRect->right  = x + w;
    outRect->bottom = y + h;
    return TRUE;
}

/* Lock-free Seqlock read of Host-owned read-only monitor rectangle (physical virtual-desktop coords) */
static BOOLEAN AgentPod_GetPhysicalMonitorRect(RECT *rc)
{
    const AGENTPOD_CFG *cfg = g_AgentPod_Cfg;
    if (cfg) {
        int tries;
        for (tries = 0; tries < 16; ++tries) {
            ULONG s1 = AgentPod_ReadU32(&cfg->cfg_seq);
            LONG l, t, r, b;
            ULONG s2;

            if (s1 & 1u) {
                SwitchToThread();
                continue;
            }
            MemoryBarrier();
            l = cfg->mon_left;
            t = cfg->mon_top;
            r = cfg->mon_right;
            b = cfg->mon_bottom;
            MemoryBarrier();
            s2 = AgentPod_ReadU32(&cfg->cfg_seq);
            if (s1 == s2) {
                if (r > l && b > t) {
                    rc->left   = l;
                    rc->top    = t;
                    rc->right  = r;
                    rc->bottom = b;
                    return TRUE;
                }
                break;
            }
        }
    }
    if (g_AgentPod_HasIniRect) {
        *rc = g_AgentPod_IniRect;
        return TRUE;
    }
    return FALSE;
}

/* Query physical vs caller-logical monitor rects for mixed-DPI virtualization (e.g. System-DPI apps on 100% virtual monitor).
 * Returns TRUE when caller is NOT Per-Monitor DPI aware and valid mapping rects were obtained. */
static BOOLEAN AgentPod_QueryDpiMonitorMapping(const RECT *physTile, RECT *outPhysMon, RECT *outLogMon, HMONITOR *outHMon)
{
    HANDLE curCtx, pmCtx, prevCtx;
    int awareness;
    HMONITOR hMon;
    MONITORINFO physMi, logMi;

    if (!__ap_GetThreadDpiAwarenessContext ||
        !__ap_GetAwarenessFromDpiAwarenessContext ||
        !__ap_SetThreadDpiAwarenessContext ||
        !__ap_MonitorFromRect ||
        !__ap_GetMonitorInfoW)
        return FALSE;

    curCtx = __ap_GetThreadDpiAwarenessContext();
    awareness = __ap_GetAwarenessFromDpiAwarenessContext(curCtx);
    if (awareness == 2 /* DPI_AWARENESS_PER_MONITOR_AWARE */)
        return FALSE;

    pmCtx = (HANDLE)(LONG_PTR)-4; /* DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 */
    prevCtx = __ap_SetThreadDpiAwarenessContext(pmCtx);
    if (!prevCtx) {
        pmCtx = (HANDLE)(LONG_PTR)-3; /* DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE */
        prevCtx = __ap_SetThreadDpiAwarenessContext(pmCtx);
    }
    if (!prevCtx)
        return FALSE;

    hMon = __ap_MonitorFromRect(physTile, MONITOR_DEFAULTTONEAREST);
    physMi.cbSize = sizeof(physMi);
    if (!hMon || !__ap_GetMonitorInfoW(hMon, &physMi)) {
        __ap_SetThreadDpiAwarenessContext(prevCtx);
        return FALSE;
    }

    __ap_SetThreadDpiAwarenessContext(prevCtx);

    logMi.cbSize = sizeof(logMi);
    if (!__ap_GetMonitorInfoW(hMon, &logMi))
        return FALSE;

    if ((physMi.rcMonitor.right - physMi.rcMonitor.left) <= 0 ||
        (physMi.rcMonitor.bottom - physMi.rcMonitor.top) <= 0 ||
        (logMi.rcMonitor.right - logMi.rcMonitor.left) <= 0 ||
        (logMi.rcMonitor.bottom - logMi.rcMonitor.top) <= 0)
        return FALSE;

    if (outPhysMon) *outPhysMon = physMi.rcMonitor;
    if (outLogMon)  *outLogMon  = logMi.rcMonitor;
    if (outHMon)    *outHMon    = hMon;
    return TRUE;
}

static BOOLEAN AgentPod_GetMonitorRect(RECT *rc)
{
    RECT phys, physMon, logMon;
    if (!AgentPod_GetPhysicalMonitorRect(&phys))
        return FALSE;

    if (AgentPod_QueryDpiMonitorMapping(&phys, &physMon, &logMon, NULL)) {
        int physW = physMon.right  - physMon.left;
        int physH = physMon.bottom - physMon.top;
        int logW  = logMon.right   - logMon.left;
        int logH  = logMon.bottom  - logMon.top;
        if (physMon.left != logMon.left || physMon.top != logMon.top || physW != logW || physH != logH) {
            rc->left   = logMon.left + MulDiv(phys.left   - physMon.left, logW, physW);
            rc->top    = logMon.top  + MulDiv(phys.top    - physMon.top,  logH, physH);
            rc->right  = logMon.left + MulDiv(phys.right  - physMon.left, logW, physW);
            rc->bottom = logMon.top  + MulDiv(phys.bottom - physMon.top,  logH, physH);
            return TRUE;
        }
    }

    *rc = phys;
    return TRUE;
}

static void AgentPod_PhysicalToLogicalPoint(LONG px, LONG py, LONG *outX, LONG *outY)
{
    RECT phys, physMon, logMon;
    if (AgentPod_GetPhysicalMonitorRect(&phys) &&
        AgentPod_QueryDpiMonitorMapping(&phys, &physMon, &logMon, NULL)) {
        int physW = physMon.right  - physMon.left;
        int physH = physMon.bottom - physMon.top;
        int logW  = logMon.right   - logMon.left;
        int logH  = logMon.bottom  - logMon.top;
        if (physMon.left != logMon.left || physMon.top != logMon.top || physW != logW || physH != logH) {
            *outX = logMon.left + MulDiv(px - physMon.left, logW, physW);
            *outY = logMon.top  + MulDiv(py - physMon.top,  logH, physH);
            return;
        }
    }
    *outX = px;
    *outY = py;
}

static void AgentPod_LogicalToPhysicalPoint(LONG lx, LONG ly, LONG *outX, LONG *outY)
{
    RECT phys, physMon, logMon;
    if (AgentPod_GetPhysicalMonitorRect(&phys) &&
        AgentPod_QueryDpiMonitorMapping(&phys, &physMon, &logMon, NULL)) {
        int physW = physMon.right  - physMon.left;
        int physH = physMon.bottom - physMon.top;
        int logW  = logMon.right   - logMon.left;
        int logH  = logMon.bottom  - logMon.top;
        if (physMon.left != logMon.left || physMon.top != logMon.top || physW != logW || physH != logH) {
            *outX = physMon.left + MulDiv(lx - logMon.left, physW, logW);
            *outY = physMon.top  + MulDiv(ly - logMon.top,  physH, logH);
            return;
        }
    }
    *outX = lx;
    *outY = ly;
}

static BOOLEAN AgentPod_IsTopLevelWindow(HWND hWnd)
{
    LONG style;
    HWND parent;

    if (!hWnd || !__sys_IsWindow || !__sys_IsWindow(hWnd))
        return FALSE;

    if (__sys_GetWindowLongW) {
        style = __sys_GetWindowLongW(hWnd, GWL_STYLE);
        if (style & WS_CHILD)
            return FALSE;
    }

    if (__sys_GetParent) {
        parent = __sys_GetParent(hWnd);
        if (parent == HWND_MESSAGE)
            return FALSE;
    }

    return TRUE;
}

static HMONITOR AgentPod_GetTargetHMonitor(void)
{
    RECT rc;
    if (AgentPod_GetPhysicalMonitorRect(&rc) && __ap_MonitorFromRect) {
        HMONITOR hMon = NULL;
        if (__ap_SetThreadDpiAwarenessContext) {
            HANDLE prevCtx = __ap_SetThreadDpiAwarenessContext((HANDLE)(LONG_PTR)-4);
            if (!prevCtx)
                prevCtx = __ap_SetThreadDpiAwarenessContext((HANDLE)(LONG_PTR)-3);
            hMon = __ap_MonitorFromRect(&rc, MONITOR_DEFAULTTONEAREST);
            if (prevCtx)
                __ap_SetThreadDpiAwarenessContext(prevCtx);
        } else {
            hMon = __ap_MonitorFromRect(&rc, MONITOR_DEFAULTTONEAREST);
        }
        if (hMon)
            return hMon;
    }
    if (__ap_MonitorFromPoint) {
        POINT pt = { 0, 0 };
        return __ap_MonitorFromPoint(pt, MONITOR_DEFAULTTOPRIMARY);
    }
    return NULL;
}

/* Cross-process clipboard lock: Named Mutex preferred, safe spinlock fallback (never breaks mutex!) */
static BOOLEAN AgentPod_ClipLock(void)
{
    if (!g_AgentPod_State)
        return FALSE;

    if (g_AgentPod_ClipMutex) {
        DWORD wr = WaitForSingleObject(g_AgentPod_ClipMutex, 2000);
        if (wr == WAIT_OBJECT_0 || wr == WAIT_ABANDONED)
            return TRUE;
        return FALSE;
    }

    {
        ULONG spins = 0;
        while (InterlockedCompareExchange(&g_AgentPod_State->clip_lock, 1, 0) != 0) {
            if (++spins > 200) {
                Sleep(1);
                if (spins > 1000)
                    return FALSE; /* Timeout safely instead of breaking mutual exclusion */
            } else {
                SwitchToThread();
            }
        }
    }
    return TRUE;
}

static void AgentPod_ClipUnlock(void)
{
    if (!g_AgentPod_State)
        return;

    if (g_AgentPod_ClipMutex) {
        ReleaseMutex(g_AgentPod_ClipMutex);
    } else {
        InterlockedExchange(&g_AgentPod_State->clip_lock, 0);
    }
}

static BOOLEAN AgentPod_IsGlobalUnlocked(HGLOBAL hMem)
{
    UINT flags;
    if (!hMem)
        return FALSE;
    flags = GlobalFlags(hMem);
    if (flags == GMEM_INVALID_HANDLE)
        return FALSE;
    return ((flags & GMEM_LOCKCOUNT) == 0) ? TRUE : FALSE;
}

/* Reclaim stale GetClipboardData HGLOBALs whose clip_seq != keepSeq and lock count == 0 */
static void AgentPod_SweepClipCacheLocked(ULONG keepSeq, BOOLEAN freeAll)
{
    int i;
    for (i = 0; i < AP_CLIP_CACHE_SLOTS; ++i) {
        HGLOBAL h = g_AgentPod_ClipCache[i].hMem;
        if (!h)
            continue;
        if (freeAll || g_AgentPod_ClipCache[i].clip_seq != keepSeq) {
            if (AgentPod_IsGlobalUnlocked(h)) {
                GlobalFree(h);
                g_AgentPod_ClipCache[i].hMem     = NULL;
                g_AgentPod_ClipCache[i].clip_seq = 0;
                g_AgentPod_ClipCache[i].format   = 0;
            }
        }
    }
}

/* Reclaim caller-handed HGLOBALs from SetClipboardData when unlocked */
static void AgentPod_SweepOwnedGlobalsLocked(void)
{
    int i;
    for (i = 0; i < AP_CLIP_OWNED_SLOTS; ++i) {
        HGLOBAL h = g_AgentPod_OwnedHandles[i];
        if (!h)
            continue;
        if (AgentPod_IsGlobalUnlocked(h)) {
            GlobalFree(h);
            g_AgentPod_OwnedHandles[i] = NULL;
        }
    }
}

static void AgentPod_TrackOwnedGlobal(HGLOBAL hMem)
{
    int i;
    if (!hMem || !g_AgentPod_ClipCsInit)
        return;

    EnterCriticalSection(&g_AgentPod_ClipCs);
    for (i = 0; i < AP_CLIP_OWNED_SLOTS; ++i) {
        if (g_AgentPod_OwnedHandles[i] == hMem) {
            LeaveCriticalSection(&g_AgentPod_ClipCs);
            return;
        }
    }
    for (i = 0; i < AP_CLIP_OWNED_SLOTS; ++i) {
        if (!g_AgentPod_OwnedHandles[i]) {
            g_AgentPod_OwnedHandles[i] = hMem;
            LeaveCriticalSection(&g_AgentPod_ClipCs);
            return;
        }
    }
    /* Table full: sweep unlocked handles and store in first free slot */
    AgentPod_SweepOwnedGlobalsLocked();
    for (i = 0; i < AP_CLIP_OWNED_SLOTS; ++i) {
        if (!g_AgentPod_OwnedHandles[i]) {
            g_AgentPod_OwnedHandles[i] = hMem;
            break;
        }
    }
    LeaveCriticalSection(&g_AgentPod_ClipCs);
}

static HGLOBAL AgentPod_LookupClipCache(ULONG seq, UINT fmt)
{
    int i;
    HGLOBAL found = NULL;
    if (!g_AgentPod_ClipCsInit)
        return NULL;

    EnterCriticalSection(&g_AgentPod_ClipCs);
    for (i = 0; i < AP_CLIP_CACHE_SLOTS; ++i) {
        if (g_AgentPod_ClipCache[i].hMem &&
            g_AgentPod_ClipCache[i].clip_seq == seq &&
            g_AgentPod_ClipCache[i].format == fmt) {
            found = g_AgentPod_ClipCache[i].hMem;
            break;
        }
    }
    LeaveCriticalSection(&g_AgentPod_ClipCs);
    return found;
}

static HGLOBAL AgentPod_StoreClipCache(ULONG seq, UINT fmt, HGLOBAL hMem)
{
    int i;
    int freeIdx = -1;
    if (!hMem || !g_AgentPod_ClipCsInit)
        return hMem;

    EnterCriticalSection(&g_AgentPod_ClipCs);
    /* First try to reclaim stale entries not matching current seq */
    AgentPod_SweepClipCacheLocked(seq, FALSE);

    for (i = 0; i < AP_CLIP_CACHE_SLOTS; ++i) {
        if (g_AgentPod_ClipCache[i].hMem &&
            g_AgentPod_ClipCache[i].clip_seq == seq &&
            g_AgentPod_ClipCache[i].format == fmt) {
            /* Another thread raced and cached the same (seq, fmt): free our duplicate */
            HGLOBAL existing = g_AgentPod_ClipCache[i].hMem;
            LeaveCriticalSection(&g_AgentPod_ClipCs);
            GlobalFree(hMem);
            return existing;
        }
        if (!g_AgentPod_ClipCache[i].hMem && freeIdx < 0)
            freeIdx = i;
    }

    if (freeIdx >= 0) {
        g_AgentPod_ClipCache[freeIdx].clip_seq = seq;
        g_AgentPod_ClipCache[freeIdx].format   = fmt;
        g_AgentPod_ClipCache[freeIdx].hMem     = hMem;
    }
    LeaveCriticalSection(&g_AgentPod_ClipCs);
    return hMem;
}

static BOOLEAN AgentPod_InitSharedMemory(void)
{
    WCHAR cfgName[160];
    WCHAR stateName[160];
    WCHAR mtxName[160];
    HANDLE hCfgMap = NULL;
    const AGENTPOD_CFG *cfgView = NULL;
    HANDLE hStateMap = NULL;
    AGENTPOD_STATE *stateView = NULL;
    HANDLE hMtx = NULL;
    int spins;

    if (!Dll_BoxName || !Dll_BoxName[0])
        return FALSE;

    Sbie_snwprintf(cfgName,   160, L"%s%s%s", AGENTPOD_SHM_PREFIX_W, Dll_BoxName, AGENTPOD_CFG_SUFFIX_W);
    Sbie_snwprintf(stateName, 160, L"%s%s%s", AGENTPOD_SHM_PREFIX_W, Dll_BoxName, AGENTPOD_STATE_SUFFIX_W);
    Sbie_snwprintf(mtxName,   160, L"%s%s%s", AGENTPOD_SHM_PREFIX_W, Dll_BoxName, AGENTPOD_CLIPMTX_SUFFIX_W);

    /* 1. Open Host-owned Read-Only control plane (_Cfg) */
    hCfgMap = OpenFileMappingW(FILE_MAP_READ, FALSE, cfgName);
    if (hCfgMap) {
        cfgView = (const AGENTPOD_CFG *)MapViewOfFile(hCfgMap, FILE_MAP_READ, 0, 0, sizeof(AGENTPOD_CFG));
        if (cfgView) {
            for (spins = 0; spins < 50; ++spins) {
                ULONG m = AgentPod_ReadU32(&cfgView->magic);
                if (m == AGENTPOD_SHM_MAGIC)
                    break;
                if (m != AGENTPOD_SHM_INIT_MAGIC)
                    break;
                Sleep(1);
            }
            if (AgentPod_ReadU32(&cfgView->magic) != AGENTPOD_SHM_MAGIC ||
                cfgView->version != AGENTPOD_SHM_VERSION) {
                UnmapViewOfFile(cfgView);
                cfgView = NULL;
                CloseHandle(hCfgMap);
                hCfgMap = NULL;
            }
        } else {
            CloseHandle(hCfgMap);
            hCfgMap = NULL;
        }
    }

    if (cfgView) {
        g_AgentPod_CfgHandle = hCfgMap;
        g_AgentPod_Cfg       = cfgView;
    } else {
        /* Standalone fallback (no Host Daemon running): build local immutable config from Sandboxie.ini */
        memset(&g_AgentPod_LocalCfg, 0, sizeof(g_AgentPod_LocalCfg));
        g_AgentPod_LocalCfg.version = AGENTPOD_SHM_VERSION;
        g_AgentPod_LocalCfg.flags   = AGENTPOD_FLAG_ENABLED |
                                      AGENTPOD_FLAG_CONFINE_MON |
                                      AGENTPOD_FLAG_VIRTUAL_INPUT |
                                      AGENTPOD_FLAG_VIRTUAL_CLIP;
        if (g_AgentPod_HideTaskbar)
            g_AgentPod_LocalCfg.flags |= AGENTPOD_FLAG_HIDE_TASKBAR;
        if (g_AgentPod_HasIniRect) {
            g_AgentPod_LocalCfg.mon_left   = g_AgentPod_IniRect.left;
            g_AgentPod_LocalCfg.mon_top    = g_AgentPod_IniRect.top;
            g_AgentPod_LocalCfg.mon_right  = g_AgentPod_IniRect.right;
            g_AgentPod_LocalCfg.mon_bottom = g_AgentPod_IniRect.bottom;
        }
        g_AgentPod_LocalCfg.cfg_seq = 2;
        g_AgentPod_LocalCfg.magic   = AGENTPOD_SHM_MAGIC;
        g_AgentPod_Cfg              = &g_AgentPod_LocalCfg;
    }

    /* 2. Open or create mutable per-Pod state plane (_State) */
    hStateMap = OpenFileMappingW(FILE_MAP_READ | FILE_MAP_WRITE, FALSE, stateName);
    if (!hStateMap) {
        hStateMap = CreateFileMappingW(
            INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE,
            0, (DWORD)sizeof(AGENTPOD_STATE), stateName);
    }
    if (!hStateMap)
        goto fail;

    stateView = (AGENTPOD_STATE *)MapViewOfFile(
        hStateMap, FILE_MAP_READ | FILE_MAP_WRITE, 0, 0, sizeof(AGENTPOD_STATE));
    if (!stateView)
        goto fail;

    /* Three-state atomic initialization (0 -> INIT -> MAGIC) prevents cross-process memset races */
    {
        ULONG prevMagic = (ULONG)InterlockedCompareExchange(
            (volatile LONG *)&stateView->magic, (LONG)AGENTPOD_SHM_INIT_MAGIC, 0);

        if (prevMagic == 0) {
            RECT mon;
            memset(((UCHAR *)stateView) + sizeof(ULONG), 0, sizeof(AGENTPOD_STATE) - sizeof(ULONG));
            stateView->version       = AGENTPOD_SHM_VERSION;
            stateView->seq           = 1;
            stateView->clip_rect_seq = 2;
            stateView->clip_seq      = 1;
            if (AgentPod_GetPhysicalMonitorRect(&mon)) {
                LONG cx = (mon.left + mon.right) / 2;
                LONG cy = (mon.top + mon.bottom) / 2;
                stateView->cursor_x   = cx;
                stateView->cursor_y   = cy;
                stateView->last_msg_x = cx;
                stateView->last_msg_y = cy;
            }
            MemoryBarrier();
            InterlockedExchange((volatile LONG *)&stateView->magic, (LONG)AGENTPOD_SHM_MAGIC);
        } else if (prevMagic == AGENTPOD_SHM_INIT_MAGIC) {
            for (spins = 0; spins < 100; ++spins) {
                if (AgentPod_ReadU32(&stateView->magic) == AGENTPOD_SHM_MAGIC)
                    break;
                Sleep(1);
            }
        }

        if (AgentPod_ReadU32(&stateView->magic) != AGENTPOD_SHM_MAGIC ||
            stateView->version != AGENTPOD_SHM_VERSION) {
            goto fail;
        }
    }

    /* 3. Open (or fallback-create) cross-process clipboard Named Mutex */
    hMtx = OpenMutexW(SYNCHRONIZE | MUTEX_MODIFY_STATE, FALSE, mtxName);
    if (!hMtx) {
        hMtx = CreateMutexW(NULL, FALSE, mtxName);
    }

    g_AgentPod_StateHandle = hStateMap;
    g_AgentPod_State       = stateView;
    g_AgentPod_ClipMutex   = hMtx;
    return TRUE;

fail:
    if (stateView)
        UnmapViewOfFile(stateView);
    if (hStateMap)
        CloseHandle(hStateMap);
    if (g_AgentPod_CfgHandle) {
        if (g_AgentPod_Cfg && g_AgentPod_Cfg != &g_AgentPod_LocalCfg)
            UnmapViewOfFile(g_AgentPod_Cfg);
        CloseHandle(g_AgentPod_CfgHandle);
        g_AgentPod_CfgHandle = NULL;
    }
    g_AgentPod_Cfg = NULL;
    return FALSE;
}

/*---------------------------------------------------------------------------
 * Status Accessors (flags strictly read from Host-owned read-only _Cfg!)
 *---------------------------------------------------------------------------*/

_FX BOOLEAN AgentPod_IsEnabled(void)
{
    if (!AgentPod_IsLiveHandle())
        return FALSE;
    return (AgentPod_ReadU32(&g_AgentPod_Cfg->flags) & AGENTPOD_FLAG_ENABLED) ? TRUE : FALSE;
}

_FX BOOLEAN AgentPod_IsConfineMonitorEnabled(void)
{
    if (!AgentPod_IsLiveHandle())
        return FALSE;
    {
        ULONG f = AgentPod_ReadU32(&g_AgentPod_Cfg->flags);
        return ((f & (AGENTPOD_FLAG_ENABLED | AGENTPOD_FLAG_CONFINE_MON)) ==
                (AGENTPOD_FLAG_ENABLED | AGENTPOD_FLAG_CONFINE_MON)) ? TRUE : FALSE;
    }
}

_FX BOOLEAN AgentPod_IsVirtualInputEnabled(void)
{
    if (!AgentPod_IsLiveHandle())
        return FALSE;
    {
        ULONG f = AgentPod_ReadU32(&g_AgentPod_Cfg->flags);
        return ((f & (AGENTPOD_FLAG_ENABLED | AGENTPOD_FLAG_VIRTUAL_INPUT)) ==
                (AGENTPOD_FLAG_ENABLED | AGENTPOD_FLAG_VIRTUAL_INPUT)) ? TRUE : FALSE;
    }
}

_FX BOOLEAN AgentPod_IsVirtualClipEnabled(void)
{
    if (!AgentPod_IsLiveHandle())
        return FALSE;
    {
        ULONG f = AgentPod_ReadU32(&g_AgentPod_Cfg->flags);
        return ((f & (AGENTPOD_FLAG_ENABLED | AGENTPOD_FLAG_VIRTUAL_CLIP)) ==
                (AGENTPOD_FLAG_ENABLED | AGENTPOD_FLAG_VIRTUAL_CLIP)) ? TRUE : FALSE;
    }
}

/*---------------------------------------------------------------------------
 * 1. Virtual Monitor Window Confinement (delegated & hooked)
 *---------------------------------------------------------------------------*/

_FX void AgentPod_AdjustCreateWindow(
    DWORD *pDwExStyle, DWORD dwStyle, HWND hWndParent,
    int *pX, int *pY, int *pWidth, int *pHeight)
{
    RECT mon;
    int monW, monH, w, h, x, y;
    BOOLEAN isHiddenZero;

    if (!AgentPod_IsConfineMonitorEnabled())
        return;

    /* Never touch child controls or message-only windows */
    if ((dwStyle & WS_CHILD) || hWndParent == HWND_MESSAGE)
        return;

    if (pDwExStyle) {
        *pDwExStyle &= ~WS_EX_TOPMOST;
        if (g_AgentPod_HideTaskbar || (AgentPod_ReadU32(&g_AgentPod_Cfg->flags) & AGENTPOD_FLAG_HIDE_TASKBAR)) {
            *pDwExStyle &= ~WS_EX_APPWINDOW;
            *pDwExStyle |= WS_EX_TOOLWINDOW;
        }
    }

    if (!AgentPod_GetMonitorRect(&mon))
        return;

    monW = mon.right - mon.left;
    monH = mon.bottom - mon.top;
    if (monW <= 0 || monH <= 0)
        return;

    w = pWidth ? *pWidth : CW_USEDEFAULT;
    h = pHeight ? *pHeight : CW_USEDEFAULT;
    x = pX ? *pX : CW_USEDEFAULT;
    y = pY ? *pY : CW_USEDEFAULT;

    /* Do not inflate hidden 0x0 utility/OLE windows (e.g. OleMainThreadWndClass) */
    isHiddenZero = (!(dwStyle & WS_VISIBLE) && w == 0 && h == 0) ? TRUE : FALSE;

    if (!isHiddenZero) {
        if (w == CW_USEDEFAULT || w <= 0)
            w = (monW > 80) ? (monW - 40) : monW;
        else if (w > monW)
            w = monW;

        if (h == CW_USEDEFAULT || h <= 0)
            h = (monH > 80) ? (monH - 40) : monH;
        else if (h > monH)
            h = monH;
    }

    if (x == CW_USEDEFAULT || y == CW_USEDEFAULT) {
        x = mon.left + (monW - w) / 2;
        y = mon.top  + (monH - h) / 2;
    } else {
        /* If window is outside the assigned monitor/tile, relocate inside it */
        if (x < mon.left || x >= mon.right)
            x = mon.left + ((monW > w) ? ((monW - w) / 2) : 0);
        if (y < mon.top || y >= mon.bottom)
            y = mon.top  + ((monH > h) ? ((monH - h) / 2) : 0);
        if (x + w > mon.right)
            x = mon.right - w;
        if (y + h > mon.bottom)
            y = mon.bottom - h;
        if (x < mon.left) x = mon.left;
        if (y < mon.top)  y = mon.top;
    }

    if (pX)      *pX = x;
    if (pY)      *pY = y;
    if (pWidth)  *pWidth = w;
    if (pHeight) *pHeight = h;
}

_FX void AgentPod_OnWindowCreated(HWND hWnd, DWORD dwStyle, HWND hWndParent)
{
    if (!AgentPod_IsEnabled() || !hWnd)
        return;

    if ((dwStyle & WS_CHILD) || hWndParent == HWND_MESSAGE)
        return;

    /* Ignore hidden / utility / 0x0 windows so they never steal initial fg_hwnd */
    if (!(dwStyle & WS_VISIBLE))
        return;

    if (__sys_GetWindowLongW) {
        LONG exStyle = __sys_GetWindowLongW(hWnd, GWL_EXSTYLE);
        if (exStyle & WS_EX_NOACTIVATE)
            return;
    }
    if (__sys_GetWindowRect) {
        RECT r = { 0, 0, 0, 0 };
        if (__sys_GetWindowRect(hWnd, &r)) {
            if ((r.right - r.left) <= 0 || (r.bottom - r.top) <= 0)
                return;
        }
    }

    /* If Pod has no live virtual foreground window yet, adopt this visible top-level window */
    if (g_AgentPod_State) {
        HWND curFg = AgentPod_ReadHwnd(&g_AgentPod_State->fg_hwnd);
        if (!curFg || !__sys_IsWindow(curFg)) {
            AgentPod_WriteHwnd(&g_AgentPod_State->fg_hwnd, hWnd);
            AgentPod_WriteHwnd(&g_AgentPod_State->active_hwnd, hWnd);
            AgentPod_WriteHwnd(&g_AgentPod_State->focus_hwnd, hWnd);
            InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);
        }
    }
}

_FX void AgentPod_AdjustMoveWindow(HWND hWnd, int *pX, int *pY, int *pW, int *pH)
{
    RECT mon;
    int monW, monH;

    if (!AgentPod_IsConfineMonitorEnabled() || !AgentPod_IsTopLevelWindow(hWnd))
        return;
    if (!AgentPod_GetMonitorRect(&mon))
        return;

    monW = mon.right - mon.left;
    monH = mon.bottom - mon.top;
    if (monW <= 0 || monH <= 0)
        return;

    if (*pW > monW) *pW = monW;
    if (*pH > monH) *pH = monH;
    if (*pX < mon.left) *pX = mon.left;
    if (*pY < mon.top)  *pY = mon.top;
    if (*pX + *pW > mon.right)  *pX = mon.right - *pW;
    if (*pY + *pH > mon.bottom) *pY = mon.bottom - *pH;
    if (*pX < mon.left) *pX = mon.left;
    if (*pY < mon.top)  *pY = mon.top;
}

_FX void AgentPod_AdjustSetWindowPos(
    HWND hWnd, HWND *pHwndInsertAfter,
    int *pX, int *pY, int *pW, int *pH, UINT *pFlags)
{
    RECT mon, cur;
    int monW, monH, x, y, w, h;
    BOOLEAN noMove, noSize;

    if (!AgentPod_IsEnabled() || !AgentPod_IsTopLevelWindow(hWnd))
        return;

    /* Never allow sandboxed top-level windows to steal host focus or become global topmost */
    if (pFlags)
        *pFlags |= SWP_NOACTIVATE;

    if (pHwndInsertAfter && (*pHwndInsertAfter == HWND_TOPMOST))
        *pHwndInsertAfter = HWND_TOP;

    if (!AgentPod_IsConfineMonitorEnabled() || !AgentPod_GetMonitorRect(&mon))
        return;

    noMove = (pFlags && (*pFlags & SWP_NOMOVE)) ? TRUE : FALSE;
    noSize = (pFlags && (*pFlags & SWP_NOSIZE)) ? TRUE : FALSE;

    if (noMove && noSize)
        return;

    monW = mon.right - mon.left;
    monH = mon.bottom - mon.top;
    if (monW <= 0 || monH <= 0)
        return;

    cur.left = cur.top = cur.right = cur.bottom = 0;
    __sys_GetWindowRect(hWnd, &cur);

    x = noMove ? cur.left : *pX;
    y = noMove ? cur.top  : *pY;
    w = noSize ? (cur.right - cur.left) : *pW;
    h = noSize ? (cur.bottom - cur.top) : *pH;

    if (w > monW) w = monW;
    if (h > monH) h = monH;

    if (noMove && !noSize) {
        /* When caller keeps current (x, y) and grows size, clamp w/h so it cannot spill past right/bottom */
        if (x >= mon.left && x < mon.right && x + w > mon.right) {
            w = mon.right - x;
            if (w < 1) w = 1;
        }
        if (y >= mon.top && y < mon.bottom && y + h > mon.bottom) {
            h = mon.bottom - y;
            if (h < 1) h = 1;
        }
    } else {
        if (x < mon.left) x = mon.left;
        if (y < mon.top)  y = mon.top;
        if (x + w > mon.right)  x = mon.right - w;
        if (y + h > mon.bottom) y = mon.bottom - h;
        if (x < mon.left) x = mon.left;
        if (y < mon.top)  y = mon.top;
    }

    if (!noMove) {
        *pX = x;
        *pY = y;
    }
    if (!noSize) {
        *pW = w;
        *pH = h;
    }
}

static BOOL WINAPI AgentPod_ShowWindow(HWND hWnd, int nCmdShow)
{
    BOOLEAN wasIconic;

    if (!AgentPod_IsEnabled() || !AgentPod_IsTopLevelWindow(hWnd))
        return __ap_ShowWindow(hWnd, nCmdShow);

    wasIconic = (__sys_IsIconic && __sys_IsIconic(hWnd)) ? TRUE : FALSE;

    /* Never steal real OS foreground when showing or maximizing a Pod window */
    if (nCmdShow == SW_SHOWMAXIMIZED || nCmdShow == SW_MAXIMIZE) {
        RECT mon;
        if (wasIconic) {
            /* Exit minimized 160x28 state first without stealing host OS focus */
            __ap_ShowWindow(hWnd, SW_SHOWNOACTIVATE);
        }
        if (AgentPod_IsConfineMonitorEnabled() && AgentPod_GetMonitorRect(&mon)) {
            __sys_SetWindowPos(
                hWnd, HWND_TOP,
                mon.left, mon.top,
                mon.right - mon.left, mon.bottom - mon.top,
                SWP_NOACTIVATE | SWP_SHOWWINDOW);
            AgentPod_SetForegroundWindow(hWnd);
            return TRUE;
        }
        return __ap_ShowWindow(hWnd, SW_SHOWNOACTIVATE);
    }

    if (nCmdShow == SW_SHOWNORMAL || nCmdShow == SW_SHOW ||
        nCmdShow == SW_RESTORE || nCmdShow == SW_SHOWDEFAULT) {
        RECT cur, mon;
        BOOL res = __ap_ShowWindow(hWnd, SW_SHOWNOACTIVATE);
        if (AgentPod_IsConfineMonitorEnabled() && AgentPod_GetMonitorRect(&mon)) {
            if (__sys_GetWindowRect(hWnd, &cur)) {
                int w = cur.right - cur.left;
                int h = cur.bottom - cur.top;
                int x = cur.left;
                int y = cur.top;
                if (w > 0 && h > 0 &&
                    (x < mon.left || x + w > mon.right || y < mon.top || y + h > mon.bottom)) {
                    AgentPod_AdjustMoveWindow(hWnd, &x, &y, &w, &h);
                    __sys_SetWindowPos(
                        hWnd, HWND_TOP, x, y, w, h,
                        SWP_NOACTIVATE | SWP_SHOWWINDOW);
                }
            }
        }
        AgentPod_SetForegroundWindow(hWnd);
        return res;
    }

    return __ap_ShowWindow(hWnd, nCmdShow);
}

static BOOL WINAPI AgentPod_SetWindowPlacement(HWND hWnd, const WINDOWPLACEMENT *lpwndpl)
{
    WINDOWPLACEMENT wp;
    RECT mon;

    if (!lpwndpl || !AgentPod_IsEnabled() || !AgentPod_IsTopLevelWindow(hWnd))
        return __ap_SetWindowPlacement(hWnd, lpwndpl);

    wp = *lpwndpl;

    if (wp.showCmd == SW_SHOWNORMAL || wp.showCmd == SW_SHOW || wp.showCmd == SW_RESTORE) {
        wp.showCmd = SW_SHOWNOACTIVATE;
    } else if (wp.showCmd == SW_SHOWMAXIMIZED) {
        wp.showCmd = SW_SHOWNOACTIVATE;
        if (AgentPod_IsConfineMonitorEnabled() && AgentPod_GetMonitorRect(&mon)) {
            wp.rcNormalPosition = mon;
        }
    }

    if (AgentPod_IsConfineMonitorEnabled() && AgentPod_GetMonitorRect(&mon)) {
        int x = wp.rcNormalPosition.left;
        int y = wp.rcNormalPosition.top;
        int w = wp.rcNormalPosition.right - wp.rcNormalPosition.left;
        int h = wp.rcNormalPosition.bottom - wp.rcNormalPosition.top;
        if (w > 0 && h > 0) {
            AgentPod_AdjustMoveWindow(hWnd, &x, &y, &w, &h);
            wp.rcNormalPosition.left   = x;
            wp.rcNormalPosition.top    = y;
            wp.rcNormalPosition.right  = x + w;
            wp.rcNormalPosition.bottom = y + h;
        }
    }

    return __ap_SetWindowPlacement(hWnd, &wp);
}

static HDWP WINAPI AgentPod_DeferWindowPos(
    HDWP hWinPosInfo, HWND hWnd, HWND hWndInsertAfter,
    int x, int y, int cx, int cy, UINT uFlags)
{
    if (AgentPod_IsEnabled() && AgentPod_IsTopLevelWindow(hWnd)) {
        AgentPod_AdjustSetWindowPos(hWnd, &hWndInsertAfter, &x, &y, &cx, &cy, &uFlags);
    }
    return __ap_DeferWindowPos(hWinPosInfo, hWnd, hWndInsertAfter, x, y, cx, cy, uFlags);
}

_FX HMONITOR AgentPod_MonitorFromWindow(HWND hWnd, DWORD dwFlags)
{
    HMONITOR hMon;
    if (AgentPod_IsConfineMonitorEnabled()) {
        hMon = AgentPod_GetTargetHMonitor();
        if (hMon)
            return hMon;
    }
    return __sys_MonitorFromWindow(hWnd, dwFlags);
}

static HMONITOR WINAPI AgentPod_MonitorFromPoint(POINT pt, DWORD dwFlags)
{
    if (AgentPod_IsConfineMonitorEnabled()) {
        HMONITOR hMon = AgentPod_GetTargetHMonitor();
        if (hMon)
            return hMon;
    }
    return __ap_MonitorFromPoint(pt, dwFlags);
}

static HMONITOR WINAPI AgentPod_MonitorFromRect(LPCRECT lprc, DWORD dwFlags)
{
    if (AgentPod_IsConfineMonitorEnabled()) {
        HMONITOR hMon = AgentPod_GetTargetHMonitor();
        if (hMon)
            return hMon;
    }
    return __ap_MonitorFromRect(lprc, dwFlags);
}

typedef struct _AP_ENUM_MON_CTX {
    HMONITOR        hTarget;
    RECT            monRect;
    MONITORENUMPROC lpfnEnum;
    LPARAM          dwData;
} AP_ENUM_MON_CTX;

static BOOL CALLBACK AgentPod_EnumDisplayMonitorsThunk(
    HMONITOR hMonitor, HDC hdcMonitor, LPRECT lprcMonitor, LPARAM dwData)
{
    AP_ENUM_MON_CTX *ctx = (AP_ENUM_MON_CTX *)(ULONG_PTR)dwData;
    if (!ctx || !ctx->lpfnEnum)
        return FALSE;
    if (hMonitor != ctx->hTarget)
        return TRUE;
    if (lprcMonitor) {
        RECT clipped;
        clipped.left   = (lprcMonitor->left   > ctx->monRect.left)   ? lprcMonitor->left   : ctx->monRect.left;
        clipped.top    = (lprcMonitor->top    > ctx->monRect.top)    ? lprcMonitor->top    : ctx->monRect.top;
        clipped.right  = (lprcMonitor->right  < ctx->monRect.right)  ? lprcMonitor->right  : ctx->monRect.right;
        clipped.bottom = (lprcMonitor->bottom < ctx->monRect.bottom) ? lprcMonitor->bottom : ctx->monRect.bottom;
        if (clipped.right > clipped.left && clipped.bottom > clipped.top)
            return ctx->lpfnEnum(hMonitor, hdcMonitor, &clipped, ctx->dwData);
        return TRUE;
    }
    return ctx->lpfnEnum(hMonitor, hdcMonitor, &ctx->monRect, ctx->dwData);
}

static BOOL WINAPI AgentPod_EnumDisplayMonitors(
    HDC hdc, LPCRECT lprcClip, MONITORENUMPROC lpfnEnum, LPARAM dwData)
{
    if (AgentPod_IsConfineMonitorEnabled() && lpfnEnum) {
        RECT mon;
        HMONITOR hTarget = AgentPod_GetTargetHMonitor();
        if (hTarget && AgentPod_GetMonitorRect(&mon)) {
            if (!hdc && !lprcClip) {
                /* Expose ONLY this Pod's virtual monitor/tile so Qt6/Chromium/Electron
                 * never see the host's primary display (e.g. 175% DPI DISPLAY1) overlapping
                 * the same coordinates after GetMonitorInfoW confinement. */
                (void)lpfnEnum(hTarget, NULL, &mon, dwData);
                return TRUE;
            }
            {
                AP_ENUM_MON_CTX ctx;
                ctx.hTarget  = hTarget;
                ctx.monRect  = mon;
                ctx.lpfnEnum = lpfnEnum;
                ctx.dwData   = dwData;
                return __ap_EnumDisplayMonitors(
                    hdc, lprcClip, AgentPod_EnumDisplayMonitorsThunk, (LPARAM)(ULONG_PTR)&ctx);
            }
        }
    }
    return __ap_EnumDisplayMonitors(hdc, lprcClip, lpfnEnum, dwData);
}

static BOOL WINAPI AgentPod_GetMonitorInfoA(HMONITOR hMonitor, LPMONITORINFO lpmi)
{
    BOOL ok = __ap_GetMonitorInfoA(hMonitor, lpmi);
    if (ok && lpmi && AgentPod_IsConfineMonitorEnabled()) {
        RECT mon;
        if (AgentPod_GetMonitorRect(&mon)) {
            lpmi->rcMonitor = mon;
            lpmi->rcWork    = mon;
            lpmi->dwFlags  |= MONITORINFOF_PRIMARY;
        }
    }
    return ok;
}

static BOOL WINAPI AgentPod_GetMonitorInfoW(HMONITOR hMonitor, LPMONITORINFO lpmi)
{
    BOOL ok = __ap_GetMonitorInfoW(hMonitor, lpmi);
    if (ok && lpmi && AgentPod_IsConfineMonitorEnabled()) {
        RECT mon;
        if (AgentPod_GetMonitorRect(&mon)) {
            lpmi->rcMonitor = mon;
            lpmi->rcWork    = mon;
            lpmi->dwFlags  |= MONITORINFOF_PRIMARY;
        }
    }
    return ok;
}

static BOOL WINAPI AgentPod_SystemParametersInfoA(
    UINT uiAction, UINT uiParam, PVOID pvParam, UINT fWinIni)
{
    if (uiAction == SPI_GETWORKAREA && pvParam && AgentPod_IsConfineMonitorEnabled()) {
        RECT mon;
        if (AgentPod_GetMonitorRect(&mon)) {
            *(RECT *)pvParam = mon;
            return TRUE;
        }
    }
    return __ap_SystemParametersInfoA(uiAction, uiParam, pvParam, fWinIni);
}

static BOOL WINAPI AgentPod_SystemParametersInfoW(
    UINT uiAction, UINT uiParam, PVOID pvParam, UINT fWinIni)
{
    if (uiAction == SPI_GETWORKAREA && pvParam && AgentPod_IsConfineMonitorEnabled()) {
        RECT mon;
        if (AgentPod_GetMonitorRect(&mon)) {
            *(RECT *)pvParam = mon;
            return TRUE;
        }
    }
    return __ap_SystemParametersInfoW(uiAction, uiParam, pvParam, fWinIni);
}

/*---------------------------------------------------------------------------
 * 2. Virtual Mouse, Cursor, Keyboard, Focus & Capture State Machine
 *---------------------------------------------------------------------------*/

static BOOL WINAPI AgentPod_GetCursorPos(LPPOINT lpPoint)
{
    if (AgentPod_IsVirtualInputEnabled() && lpPoint) {
        LONG px = AgentPod_ReadI32(&g_AgentPod_State->cursor_x);
        LONG py = AgentPod_ReadI32(&g_AgentPod_State->cursor_y);
        AgentPod_PhysicalToLogicalPoint(px, py, &lpPoint->x, &lpPoint->y);
        return TRUE;
    }
    return __ap_GetCursorPos(lpPoint);
}

static BOOL WINAPI AgentPod_GetPhysicalCursorPos(LPPOINT lpPoint)
{
    if (AgentPod_IsVirtualInputEnabled() && lpPoint) {
        lpPoint->x = AgentPod_ReadI32(&g_AgentPod_State->cursor_x);
        lpPoint->y = AgentPod_ReadI32(&g_AgentPod_State->cursor_y);
        return TRUE;
    }
    return __ap_GetPhysicalCursorPos(lpPoint);
}

_FX BOOL AgentPod_SetCursorPos(int x, int y)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        RECT mon;
        LONG px, py;
        AgentPod_LogicalToPhysicalPoint(x, y, &px, &py);
        if (AgentPod_IsConfineMonitorEnabled() && AgentPod_GetPhysicalMonitorRect(&mon)) {
            if (px < mon.left) px = mon.left;
            if (px >= mon.right) px = mon.right - 1;
            if (py < mon.top) py = mon.top;
            if (py >= mon.bottom) py = mon.bottom - 1;
        }
        InterlockedExchange(&g_AgentPod_State->cursor_x, px);
        InterlockedExchange(&g_AgentPod_State->cursor_y, py);
        InterlockedExchange(&g_AgentPod_State->last_msg_x, px);
        InterlockedExchange(&g_AgentPod_State->last_msg_y, py);
        InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);
        return TRUE;
    }
    return __sys_SetCursorPos(x, y);
}

static DWORD WINAPI AgentPod_GetMessagePos(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        LONG lx, ly;
        AgentPod_PhysicalToLogicalPoint(
            AgentPod_ReadI32(&g_AgentPod_State->last_msg_x),
            AgentPod_ReadI32(&g_AgentPod_State->last_msg_y),
            &lx, &ly);
        return (DWORD)MAKELPARAM((USHORT)(SHORT)lx, (USHORT)(SHORT)ly);
    }
    return __ap_GetMessagePos();
}

static __inline void AgentPod_PatchMsgPt(LPMSG lpMsg)
{
    if (lpMsg && AgentPod_IsVirtualInputEnabled()) {
        AgentPod_PhysicalToLogicalPoint(
            AgentPod_ReadI32(&g_AgentPod_State->last_msg_x),
            AgentPod_ReadI32(&g_AgentPod_State->last_msg_y),
            &lpMsg->pt.x, &lpMsg->pt.y);
    }
}

static BOOL WINAPI AgentPod_GetMessageA(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax)
{
    BOOL ret = __ap_GetMessageA(lpMsg, hWnd, wMsgFilterMin, wMsgFilterMax);
    if (ret != -1)
        AgentPod_PatchMsgPt(lpMsg);
    return ret;
}

static BOOL WINAPI AgentPod_GetMessageW(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax)
{
    BOOL ret = __ap_GetMessageW(lpMsg, hWnd, wMsgFilterMin, wMsgFilterMax);
    if (ret != -1)
        AgentPod_PatchMsgPt(lpMsg);
    return ret;
}

static BOOL WINAPI AgentPod_PeekMessageA(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax, UINT wRemoveMsg)
{
    BOOL ret = __ap_PeekMessageA(lpMsg, hWnd, wMsgFilterMin, wMsgFilterMax, wRemoveMsg);
    if (ret)
        AgentPod_PatchMsgPt(lpMsg);
    return ret;
}

static BOOL WINAPI AgentPod_PeekMessageW(LPMSG lpMsg, HWND hWnd, UINT wMsgFilterMin, UINT wMsgFilterMax, UINT wRemoveMsg)
{
    BOOL ret = __ap_PeekMessageW(lpMsg, hWnd, wMsgFilterMin, wMsgFilterMax, wRemoveMsg);
    if (ret)
        AgentPod_PatchMsgPt(lpMsg);
    return ret;
}

static BOOL WINAPI AgentPod_TrackMouseEvent(LPTRACKMOUSEEVENT lpEventTrack)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        if (!lpEventTrack || lpEventTrack->cbSize < sizeof(TRACKMOUSEEVENT)) {
            SetLastError(ERROR_INVALID_PARAMETER);
            return FALSE;
        }
        /* In virtual-input mode the host physical cursor is never inside the
         * virtual monitor; letting win32k TrackMouseEvent(TME_LEAVE) run posts
         * a spurious WM_MOUSELEAVE right after WM_MOUSEMOVE / WM_LBUTTONDOWN,
         * clearing QMenu::activeAction() before WM_LBUTTONUP arrives. */
        if (lpEventTrack->dwFlags & TME_QUERY) {
            lpEventTrack->dwFlags = 0;
            lpEventTrack->hwndTrack = NULL;
            lpEventTrack->dwHoverTime = 0;
        }
        return TRUE;
    }
    return __ap_TrackMouseEvent(lpEventTrack);
}

_FX BOOL AgentPod_ClipCursor(const RECT *lpRect)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        ULONG s = AgentPod_ReadU32(&g_AgentPod_State->clip_rect_seq);
        if (s & 1u)
            s++;
        InterlockedExchange((volatile LONG *)&g_AgentPod_State->clip_rect_seq, (LONG)(s + 1));
        MemoryBarrier();
        if (lpRect) {
            g_AgentPod_State->clip_left      = lpRect->left;
            g_AgentPod_State->clip_top       = lpRect->top;
            g_AgentPod_State->clip_right     = lpRect->right;
            g_AgentPod_State->clip_bottom    = lpRect->bottom;
            g_AgentPod_State->cursor_clipped = 1;
        } else {
            g_AgentPod_State->cursor_clipped = 0;
        }
        MemoryBarrier();
        InterlockedExchange((volatile LONG *)&g_AgentPod_State->clip_rect_seq, (LONG)(s + 2));
        return TRUE;
    }
    return __sys_ClipCursor(lpRect);
}

static BOOL WINAPI AgentPod_GetClipCursor(LPRECT lpRect)
{
    if (AgentPod_IsVirtualInputEnabled() && lpRect) {
        int tries;
        for (tries = 0; tries < 16; ++tries) {
            ULONG s1 = AgentPod_ReadU32(&g_AgentPod_State->clip_rect_seq);
            ULONG clipped;
            RECT r;
            ULONG s2;

            if (s1 & 1u) {
                SwitchToThread();
                continue;
            }
            MemoryBarrier();
            clipped  = g_AgentPod_State->cursor_clipped;
            r.left   = g_AgentPod_State->clip_left;
            r.top    = g_AgentPod_State->clip_top;
            r.right  = g_AgentPod_State->clip_right;
            r.bottom = g_AgentPod_State->clip_bottom;
            MemoryBarrier();
            s2 = AgentPod_ReadU32(&g_AgentPod_State->clip_rect_seq);
            if (s1 == s2) {
                if (clipped) {
                    *lpRect = r;
                    return TRUE;
                }
                break;
            }
        }
        if (AgentPod_GetMonitorRect(lpRect))
            return TRUE;
    }
    return __ap_GetClipCursor(lpRect);
}

static SHORT WINAPI AgentPod_GetKeyState(int nVirtKey)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        if (nVirtKey >= 0 && nVirtKey < 256) {
            UCHAR s = g_AgentPod_State->key_state[nVirtKey];
            USHORT res = ((s & 0x80) ? 0x8000u : 0u) | (s & 0x01u);
            return (SHORT)res;
        }
        return 0;
    }
    return __ap_GetKeyState(nVirtKey);
}

static SHORT WINAPI AgentPod_GetAsyncKeyState(int vKey)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        if (vKey >= 0 && vKey < 256) {
            UCHAR s = g_AgentPod_State->key_state[vKey];
            /* Atomic read-and-clear prevents lost keypress transitions */
            char latched = _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_pressed_since[vKey], 0);
            USHORT res = ((s & 0x80) ? 0x8000u : 0u) | (latched ? 0x0001u : 0u);
            return (SHORT)res;
        }
        return 0;
    }
    return __ap_GetAsyncKeyState(vKey);
}

static BOOL WINAPI AgentPod_GetKeyboardState(PBYTE lpKeyState)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        if (!lpKeyState) {
            SetLastError(ERROR_INVALID_PARAMETER);
            return FALSE;
        }
        memcpy(lpKeyState, (const void *)g_AgentPod_State->key_state, 256);
        return TRUE;
    }
    return __ap_GetKeyboardState(lpKeyState);
}

/* Absorb synthetic hardware keybd_event / mouse_event so sandbox apps never interfere with host OS */
static VOID WINAPI AgentPod_keybd_event(BYTE bVk, BYTE bScan, DWORD dwFlags, ULONG_PTR dwExtraInfo)
{
    (void)bScan;
    (void)dwExtraInfo;
    if (AgentPod_IsVirtualInputEnabled()) {
        if (dwFlags & KEYEVENTF_KEYUP) {
            _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[bVk], 0);
        } else {
            _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[bVk], (char)0x80);
            _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_pressed_since[bVk], 1);
        }
        InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);
        return;
    }
    __ap_keybd_event(bVk, bScan, dwFlags, dwExtraInfo);
}

static VOID WINAPI AgentPod_mouse_event(DWORD dwFlags, DWORD dx, DWORD dy, DWORD dwData, ULONG_PTR dwExtraInfo)
{
    (void)dwData;
    (void)dwExtraInfo;
    if (AgentPod_IsVirtualInputEnabled()) {
        if (dwFlags & MOUSEEVENTF_MOVE) {
            int cx = AgentPod_ReadI32(&g_AgentPod_State->cursor_x);
            int cy = AgentPod_ReadI32(&g_AgentPod_State->cursor_y);
            if (dwFlags & MOUSEEVENTF_ABSOLUTE) {
                RECT mon;
                if (AgentPod_GetMonitorRect(&mon)) {
                    cx = mon.left + (int)(((LONGLONG)dx * (mon.right - mon.left)) / 65535);
                    cy = mon.top  + (int)(((LONGLONG)dy * (mon.bottom - mon.top)) / 65535);
                }
            } else {
                cx += (int)(LONG)dx;
                cy += (int)(LONG)dy;
            }
            AgentPod_SetCursorPos(cx, cy);
        }
        if (dwFlags & MOUSEEVENTF_LEFTDOWN)   _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[VK_LBUTTON], (char)0x80);
        if (dwFlags & MOUSEEVENTF_LEFTUP)     _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[VK_LBUTTON], 0);
        if (dwFlags & MOUSEEVENTF_RIGHTDOWN)  _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[VK_RBUTTON], (char)0x80);
        if (dwFlags & MOUSEEVENTF_RIGHTUP)    _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[VK_RBUTTON], 0);
        if (dwFlags & MOUSEEVENTF_MIDDLEDOWN) _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[VK_MBUTTON], (char)0x80);
        if (dwFlags & MOUSEEVENTF_MIDDLEUP)   _InterlockedExchange8((volatile char *)&g_AgentPod_State->key_state[VK_MBUTTON], 0);
        InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);
        return;
    }
    __ap_mouse_event(dwFlags, dx, dy, dwData, dwExtraInfo);
}

static HWND WINAPI AgentPod_GetForegroundWindow(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND fg = AgentPod_ReadHwnd(&g_AgentPod_State->fg_hwnd);
        if (fg && __sys_IsWindow(fg))
            return fg;
        fg = AgentPod_ReadHwnd(&g_AgentPod_State->active_hwnd);
        if (fg && __sys_IsWindow(fg))
            return fg;
    }
    return __ap_GetForegroundWindow();
}

static HWND WINAPI AgentPod_GetActiveWindow(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND act = AgentPod_ReadHwnd(&g_AgentPod_State->active_hwnd);
        if (act && __sys_IsWindow(act)) {
            /* Win32 contract: GetActiveWindow returns HWND only if owned by calling thread */
            if (__sys_GetWindowThreadProcessId(act, NULL) == GetCurrentThreadId())
                return act;
        }
        return NULL;
    }
    return __ap_GetActiveWindow();
}

static HWND WINAPI AgentPod_GetFocus(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        DWORD tid = GetCurrentThreadId();
        HWND foc = AgentPod_ReadHwnd(&g_AgentPod_State->focus_hwnd);
        if (foc && __sys_IsWindow(foc) && __sys_GetWindowThreadProcessId(foc, NULL) == tid)
            return foc;
        foc = AgentPod_ReadHwnd(&g_AgentPod_State->active_hwnd);
        if (foc && __sys_IsWindow(foc) && __sys_GetWindowThreadProcessId(foc, NULL) == tid)
            return foc;
        return NULL;
    }
    return __ap_GetFocus();
}

static HWND WINAPI AgentPod_SetFocus(HWND hWnd)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        DWORD tid = GetCurrentThreadId();
        HWND prev = AgentPod_ReadHwnd(&g_AgentPod_State->focus_hwnd);

        if (hWnd && (!__sys_IsWindow(hWnd) || __sys_GetWindowThreadProcessId(hWnd, NULL) != tid)) {
            SetLastError(ERROR_INVALID_WINDOW_HANDLE);
            return NULL;
        }

        AgentPod_WriteHwnd(&g_AgentPod_State->focus_hwnd, hWnd);
        InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);

        if (g_AgentPod_FocusTlsIdx != TLS_OUT_OF_INDEXES &&
            TlsGetValue(g_AgentPod_FocusTlsIdx) == NULL &&
            prev != hWnd) {
            TlsSetValue(g_AgentPod_FocusTlsIdx, (LPVOID)1);
            if (prev && __sys_IsWindow(prev) && __sys_GetWindowThreadProcessId(prev, NULL) == tid)
                __sys_SendMessageW(prev, WM_KILLFOCUS, (WPARAM)hWnd, 0);
            if (hWnd && __sys_IsWindow(hWnd))
                __sys_SendMessageW(hWnd, WM_SETFOCUS, (WPARAM)prev, 0);
            TlsSetValue(g_AgentPod_FocusTlsIdx, NULL);
        }

        return (prev && __sys_IsWindow(prev)) ? prev : NULL;
    }
    return __ap_SetFocus(hWnd);
}

_FX BOOL AgentPod_SetForegroundWindow(HWND hWnd)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        if (!hWnd || !__sys_IsWindow(hWnd)) {
            SetLastError(ERROR_INVALID_WINDOW_HANDLE);
            return FALSE;
        }
        AgentPod_WriteHwnd(&g_AgentPod_State->fg_hwnd, hWnd);
        AgentPod_WriteHwnd(&g_AgentPod_State->active_hwnd, hWnd);
        InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);

        /* Raise Z-order within virtual monitor without stealing OS focus */
        __sys_SetWindowPos(
            hWnd, HWND_TOP, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        return TRUE;
    }
    return __sys_SetForegroundWindow(hWnd);
}

_FX HWND AgentPod_SetActiveWindow(HWND hWnd)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND prev = AgentPod_ReadHwnd(&g_AgentPod_State->active_hwnd);
        if (hWnd && __sys_IsWindow(hWnd)) {
            AgentPod_WriteHwnd(&g_AgentPod_State->active_hwnd, hWnd);
            AgentPod_WriteHwnd(&g_AgentPod_State->fg_hwnd, hWnd);
            InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);
            __sys_SetWindowPos(
                hWnd, HWND_TOP, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        }
        return (prev && __sys_IsWindow(prev)) ? prev : NULL;
    }
    return __sys_SetActiveWindow(hWnd);
}

_FX BOOL AgentPod_BringWindowToTop(HWND hWnd)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        if (!hWnd || !__sys_IsWindow(hWnd))
            return FALSE;
        return __sys_SetWindowPos(
            hWnd, HWND_TOP, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    }
    return __sys_BringWindowToTop(hWnd);
}

_FX void AgentPod_SwitchToThisWindow(HWND hWnd, BOOL fAlt)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        AgentPod_SetForegroundWindow(hWnd);
        return;
    }
    __sys_SwitchToThisWindow(hWnd, fAlt);
}

static HWND WINAPI AgentPod_SetCapture(HWND hWnd)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND prev = AgentPod_ReadHwnd(&g_AgentPod_State->capture_hwnd);
        AgentPod_WriteHwnd(&g_AgentPod_State->capture_hwnd, hWnd);
        InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);
        if (prev && prev != hWnd && __sys_IsWindow(prev) && __sys_SendNotifyMessageW) {
            __sys_SendNotifyMessageW(prev, WM_CAPTURECHANGED, 0, (LPARAM)hWnd);
        }
        return (prev && __sys_IsWindow(prev)) ? prev : NULL;
    }
    return __ap_SetCapture(hWnd);
}

static HWND WINAPI AgentPod_GetCapture(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND cap = AgentPod_ReadHwnd(&g_AgentPod_State->capture_hwnd);
        if (cap && __sys_IsWindow(cap) &&
            __sys_GetWindowThreadProcessId(cap, NULL) == GetCurrentThreadId()) {
            return cap;
        }
        return NULL;
    }
    return __ap_GetCapture();
}

static BOOL WINAPI AgentPod_ReleaseCapture(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND prev = AgentPod_ReadHwnd(&g_AgentPod_State->capture_hwnd);
        if (prev && __sys_IsWindow(prev) &&
            __sys_GetWindowThreadProcessId(prev, NULL) == GetCurrentThreadId()) {
            AgentPod_WriteHwnd(&g_AgentPod_State->capture_hwnd, NULL);
            InterlockedIncrement((volatile LONG *)&g_AgentPod_State->seq);
            if (__sys_SendNotifyMessageW) {
                __sys_SendNotifyMessageW(prev, WM_CAPTURECHANGED, 0, 0);
            }
        }
        return TRUE;
    }
    return __ap_ReleaseCapture();
}

/*---------------------------------------------------------------------------
 * 3. Pod-Scoped Virtual Clipboard (TOCTOU-free, NUL-safe, UAF-safe, OLE-safe)
 *---------------------------------------------------------------------------*/

_FX BOOL AgentPod_OpenClipboard(HWND hWndNewOwner)
{
    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_OpenClipboard(hWndNewOwner);

    if (g_AgentPod_ClipCsInit)
        EnterCriticalSection(&g_AgentPod_ClipCs);

    g_AgentPod_ClipOpen     = TRUE;
    g_AgentPod_ClipOpenHwnd = hWndNewOwner;
    g_AgentPod_ClipOpenTid  = GetCurrentThreadId();

    if (g_AgentPod_ClipCsInit)
        LeaveCriticalSection(&g_AgentPod_ClipCs);

    return TRUE;
}

_FX BOOL AgentPod_CloseClipboard(void)
{
    ULONG curSeq = 0;

    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_CloseClipboard();

    if (g_AgentPod_State)
        curSeq = AgentPod_ReadU32(&g_AgentPod_State->clip_seq);

    if (g_AgentPod_ClipCsInit)
        EnterCriticalSection(&g_AgentPod_ClipCs);

    g_AgentPod_ClipOpen     = FALSE;
    g_AgentPod_ClipOpenHwnd = NULL;
    g_AgentPod_ClipOpenTid  = 0;

    /* Safely sweep only stale HGLOBALs with lock count == 0 */
    AgentPod_SweepClipCacheLocked(curSeq, FALSE);

    if (g_AgentPod_ClipCsInit)
        LeaveCriticalSection(&g_AgentPod_ClipCs);

    return TRUE;
}

_FX BOOL AgentPod_EmptyClipboard(void)
{
    ULONG newSeq = 0;

    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_EmptyClipboard();

    if (AgentPod_ClipLock()) {
        g_AgentPod_State->clip_format = 0;
        g_AgentPod_State->clip_size   = 0;
        AgentPod_WriteHwnd(&g_AgentPod_State->clip_owner_hwnd, g_AgentPod_ClipOpenHwnd);
        newSeq = (ULONG)InterlockedIncrement((volatile LONG *)&g_AgentPod_State->clip_seq);
        AgentPod_ClipUnlock();
    }

    if (g_AgentPod_ClipCsInit) {
        EnterCriticalSection(&g_AgentPod_ClipCs);
        g_AgentPod_DelayedFormat = 0;
        g_AgentPod_DelayedOwner  = NULL;
        AgentPod_SweepClipCacheLocked(newSeq, FALSE);
        AgentPod_SweepOwnedGlobalsLocked();
        LeaveCriticalSection(&g_AgentPod_ClipCs);
    }

    return TRUE;
}

_FX HANDLE AgentPod_SetClipboardData(UINT uFormat, HANDLE hMem)
{
    SIZE_T sz;
    SIZE_T writeSz;
    void *ptr;
    BOOLEAN isTextFmt;

    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_SetClipboardData(uFormat, hMem);

    isTextFmt = (uFormat == CF_UNICODETEXT || uFormat == CF_TEXT || uFormat == CF_OEMTEXT) ? TRUE : FALSE;

    /* OLE / Firefox Delayed Rendering: defer WM_RENDERFORMAT until GetClipboardData() to avoid deadlock */
    if (!hMem) {
        if (isTextFmt && g_AgentPod_ClipCsInit) {
            EnterCriticalSection(&g_AgentPod_ClipCs);
            if (g_AgentPod_DelayedFormat != CF_UNICODETEXT || uFormat == CF_UNICODETEXT) {
                g_AgentPod_DelayedFormat = uFormat;
                g_AgentPod_DelayedOwner  = g_AgentPod_ClipOpenHwnd;
            }
            LeaveCriticalSection(&g_AgentPod_ClipCs);
        }
        return NULL;
    }

    sz = GlobalSize(hMem);
    if (sz == 0)
        return NULL;

    ptr = GlobalLock(hMem);
    if (!ptr)
        return NULL;

    writeSz = sz;
    if (writeSz > AGENTPOD_CLIP_MAX_BYTES)
        writeSz = AGENTPOD_CLIP_MAX_BYTES;

    if (AgentPod_ClipLock()) {
        /* Only let text formats overwrite text; prevent OlePrivateData binary blobs from clobbering text */
        if (isTextFmt) {
            if (g_AgentPod_State->clip_format != CF_UNICODETEXT ||
                uFormat == CF_UNICODETEXT ||
                g_AgentPod_State->clip_size == 0) {

                if (uFormat == CF_UNICODETEXT) {
                    /* Guarantee even byte length and NUL WCHAR termination even after truncation */
                    writeSz &= ~(SIZE_T)1;
                    if (writeSz < sizeof(WCHAR)) {
                        g_AgentPod_State->clip_data[0] = 0;
                        g_AgentPod_State->clip_data[1] = 0;
                        writeSz = sizeof(WCHAR);
                    } else {
                        memcpy(g_AgentPod_State->clip_data, ptr, writeSz);
                        if (((WCHAR *)g_AgentPod_State->clip_data)[(writeSz / sizeof(WCHAR)) - 1] != L'\0') {
                            if (writeSz + sizeof(WCHAR) <= AGENTPOD_CLIP_MAX_BYTES) {
                                g_AgentPod_State->clip_data[writeSz]     = 0;
                                g_AgentPod_State->clip_data[writeSz + 1] = 0;
                                writeSz += sizeof(WCHAR);
                            } else {
                                g_AgentPod_State->clip_data[writeSz - 2] = 0;
                                g_AgentPod_State->clip_data[writeSz - 1] = 0;
                            }
                        }
                    }
                } else {
                    /* CF_TEXT / CF_OEMTEXT: guarantee NUL byte termination even after truncation */
                    memcpy(g_AgentPod_State->clip_data, ptr, writeSz);
                    if (g_AgentPod_State->clip_data[writeSz - 1] != '\0') {
                        if (writeSz + 1 <= AGENTPOD_CLIP_MAX_BYTES) {
                            g_AgentPod_State->clip_data[writeSz] = '\0';
                            writeSz += 1;
                        } else {
                            g_AgentPod_State->clip_data[writeSz - 1] = '\0';
                        }
                    }
                }

                g_AgentPod_State->clip_format = uFormat;
                g_AgentPod_State->clip_size   = (ULONG)writeSz;
                AgentPod_WriteHwnd(&g_AgentPod_State->clip_owner_hwnd, g_AgentPod_ClipOpenHwnd);
                InterlockedIncrement((volatile LONG *)&g_AgentPod_State->clip_seq);
            }
        } else if (g_AgentPod_State->clip_size == 0 && (uFormat == CF_DIB || uFormat == CF_DIBV5)) {
            memcpy(g_AgentPod_State->clip_data, ptr, writeSz);
            g_AgentPod_State->clip_format = uFormat;
            g_AgentPod_State->clip_size   = (ULONG)writeSz;
            AgentPod_WriteHwnd(&g_AgentPod_State->clip_owner_hwnd, g_AgentPod_ClipOpenHwnd);
            InterlockedIncrement((volatile LONG *)&g_AgentPod_State->clip_seq);
        }
        AgentPod_ClipUnlock();
    }

    GlobalUnlock(hMem);

    /* Clear any fulfilled delayed format and track caller's hMem for deferred cleanup */
    if (isTextFmt && g_AgentPod_ClipCsInit) {
        EnterCriticalSection(&g_AgentPod_ClipCs);
        if (g_AgentPod_DelayedFormat == uFormat) {
            g_AgentPod_DelayedFormat = 0;
            g_AgentPod_DelayedOwner  = NULL;
        }
        LeaveCriticalSection(&g_AgentPod_ClipCs);
    }
    AgentPod_TrackOwnedGlobal((HGLOBAL)hMem);
    return hMem;
}

static void AgentPod_FlushDelayedRenderIfNeeded(UINT requestedFmt)
{
    UINT delayedFmt = 0;
    HWND delayedOwner = NULL;

    if (!g_AgentPod_ClipCsInit || !__sys_SendMessageW)
        return;

    EnterCriticalSection(&g_AgentPod_ClipCs);
    if (g_AgentPod_DelayedFormat != 0 && g_AgentPod_DelayedOwner != NULL) {
        if (g_AgentPod_DelayedFormat == requestedFmt ||
            ((requestedFmt == CF_UNICODETEXT || requestedFmt == CF_TEXT || requestedFmt == CF_OEMTEXT) &&
             (g_AgentPod_DelayedFormat == CF_UNICODETEXT || g_AgentPod_DelayedFormat == CF_TEXT || g_AgentPod_DelayedFormat == CF_OEMTEXT))) {
            delayedFmt   = g_AgentPod_DelayedFormat;
            delayedOwner = g_AgentPod_DelayedOwner;
            g_AgentPod_DelayedFormat = 0;
            g_AgentPod_DelayedOwner  = NULL;
        }
    }
    LeaveCriticalSection(&g_AgentPod_ClipCs);

    if (delayedFmt && delayedOwner && __sys_IsWindow && __sys_IsWindow(delayedOwner)) {
        if (InterlockedCompareExchange(&g_AgentPod_InRenderFormat, 1, 0) == 0) {
            __sys_SendMessageW(delayedOwner, WM_RENDERFORMAT, (WPARAM)delayedFmt, 0);
            InterlockedExchange(&g_AgentPod_InRenderFormat, 0);
        }
    }
}

_FX HANDLE AgentPod_GetClipboardData(UINT uFormat)
{
    HGLOBAL hRet = NULL;
    HGLOBAL cached = NULL;
    UINT storedFmt = 0;
    ULONG storedSize = 0;
    ULONG storedSeq = 0;
    UCHAR *localBuf = NULL;

    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_GetClipboardData(uFormat);

    /* Lazily realize OLE delayed-rendered clipboard content before snapshotting SHM */
    AgentPod_FlushDelayedRenderIfNeeded(uFormat);

    /* Copy SHM clipboard payload to a local buffer under lock to eliminate TOCTOU races */
    if (!AgentPod_ClipLock())
        return NULL;

    storedFmt  = g_AgentPod_State->clip_format;
    storedSize = g_AgentPod_State->clip_size;
    storedSeq  = AgentPod_ReadU32(&g_AgentPod_State->clip_seq);

    if (storedSize > 0 && storedSize <= AGENTPOD_CLIP_MAX_BYTES) {
        cached = AgentPod_LookupClipCache(storedSeq, uFormat);
        if (!cached) {
            localBuf = (UCHAR *)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)storedSize + 4);
            if (localBuf) {
                memcpy(localBuf, g_AgentPod_State->clip_data, storedSize);
                localBuf[storedSize]     = 0;
                localBuf[storedSize + 1] = 0;
                localBuf[storedSize + 2] = 0;
                localBuf[storedSize + 3] = 0;
            }
        }
    }
    AgentPod_ClipUnlock();

    if (cached)
        return cached;

    if (!localBuf)
        return NULL;

    /* Perform format matching / codepage conversion completely lock-free on our local snapshot */
    if (uFormat == storedFmt) {
        SIZE_T allocSz = storedSize;
        if (uFormat == CF_UNICODETEXT && (allocSz < 2 || ((WCHAR *)localBuf)[(allocSz / 2) - 1] != L'\0')) {
            allocSz = (allocSz & ~(SIZE_T)1) + sizeof(WCHAR);
        } else if ((uFormat == CF_TEXT || uFormat == CF_OEMTEXT) && localBuf[allocSz - 1] != '\0') {
            allocSz += 1;
        }
        hRet = GlobalAlloc(GMEM_MOVEABLE, allocSz);
        if (hRet) {
            void *dst = GlobalLock(hRet);
            if (dst) {
                memcpy(dst, localBuf, allocSz);
                GlobalUnlock(hRet);
            } else {
                GlobalFree(hRet);
                hRet = NULL;
            }
        }
    } else if (uFormat == CF_UNICODETEXT && (storedFmt == CF_TEXT || storedFmt == CF_OEMTEXT)) {
        UINT cp = (storedFmt == CF_OEMTEXT) ? CP_OEMCP : CP_ACP;
        int wlen = MultiByteToWideChar(cp, 0, (const char *)localBuf, (int)storedSize, NULL, 0);
        if (wlen > 0) {
            hRet = GlobalAlloc(GMEM_MOVEABLE, (SIZE_T)(wlen + 1) * sizeof(WCHAR));
            if (hRet) {
                WCHAR *dst = (WCHAR *)GlobalLock(hRet);
                if (dst) {
                    int n = MultiByteToWideChar(cp, 0, (const char *)localBuf, (int)storedSize, dst, wlen);
                    dst[n] = L'\0';
                    GlobalUnlock(hRet);
                } else {
                    GlobalFree(hRet);
                    hRet = NULL;
                }
            }
        }
    } else if ((uFormat == CF_TEXT || uFormat == CF_OEMTEXT) && storedFmt == CF_UNICODETEXT) {
        UINT cp = (uFormat == CF_OEMTEXT) ? CP_OEMCP : CP_ACP;
        int wchars = (int)(storedSize / sizeof(WCHAR));
        int alen = WideCharToMultiByte(cp, 0, (const WCHAR *)localBuf, wchars, NULL, 0, NULL, NULL);
        if (alen > 0) {
            hRet = GlobalAlloc(GMEM_MOVEABLE, (SIZE_T)(alen + 1));
            if (hRet) {
                char *dst = (char *)GlobalLock(hRet);
                if (dst) {
                    int n = WideCharToMultiByte(cp, 0, (const WCHAR *)localBuf, wchars, dst, alen, NULL, NULL);
                    dst[n] = '\0';
                    GlobalUnlock(hRet);
                } else {
                    GlobalFree(hRet);
                    hRet = NULL;
                }
            }
        }
    }

    HeapFree(GetProcessHeap(), 0, localBuf);
    return AgentPod_StoreClipCache(storedSeq, uFormat, hRet);
}

static BOOL WINAPI AgentPod_IsClipboardFormatAvailable(UINT format)
{
    UINT storedFmt;
    ULONG storedSize;
    UINT delayedFmt = 0;

    if (!AgentPod_IsVirtualClipEnabled())
        return __ap_IsClipboardFormatAvailable(format);

    if (g_AgentPod_ClipCsInit) {
        EnterCriticalSection(&g_AgentPod_ClipCs);
        delayedFmt = g_AgentPod_DelayedFormat;
        LeaveCriticalSection(&g_AgentPod_ClipCs);
    }
    if (delayedFmt != 0) {
        if (format == delayedFmt)
            return TRUE;
        if ((format == CF_UNICODETEXT || format == CF_TEXT || format == CF_OEMTEXT) &&
            (delayedFmt == CF_UNICODETEXT || delayedFmt == CF_TEXT || delayedFmt == CF_OEMTEXT))
            return TRUE;
    }

    storedFmt  = AgentPod_ReadU32(&g_AgentPod_State->clip_format);
    storedSize = AgentPod_ReadU32(&g_AgentPod_State->clip_size);
    if (storedSize == 0)
        return FALSE;

    if (format == storedFmt)
        return TRUE;

    if ((format == CF_UNICODETEXT || format == CF_TEXT || format == CF_OEMTEXT) &&
        (storedFmt == CF_UNICODETEXT || storedFmt == CF_TEXT || storedFmt == CF_OEMTEXT))
        return TRUE;

    return FALSE;
}

static DWORD WINAPI AgentPod_GetClipboardSequenceNumber(void)
{
    if (AgentPod_IsVirtualClipEnabled())
        return (DWORD)AgentPod_ReadU32(&g_AgentPod_State->clip_seq);
    return __ap_GetClipboardSequenceNumber();
}

static HWND WINAPI AgentPod_GetOpenClipboardWindow(void)
{
    if (AgentPod_IsVirtualClipEnabled()) {
        HWND openHwnd = NULL;
        if (g_AgentPod_ClipCsInit) {
            EnterCriticalSection(&g_AgentPod_ClipCs);
            openHwnd = g_AgentPod_ClipOpen ? g_AgentPod_ClipOpenHwnd : NULL;
            LeaveCriticalSection(&g_AgentPod_ClipCs);
        }
        return openHwnd;
    }
    return __ap_GetOpenClipboardWindow();
}

static HWND WINAPI AgentPod_GetClipboardOwner(void)
{
    if (AgentPod_IsVirtualClipEnabled())
        return AgentPod_ReadHwnd(&g_AgentPod_State->clip_owner_hwnd);
    return __ap_GetClipboardOwner();
}

static UINT WINAPI AgentPod_EnumClipboardFormats(UINT format)
{
    UINT storedFmt;
    ULONG storedSize;

    if (!AgentPod_IsVirtualClipEnabled())
        return __ap_EnumClipboardFormats(format);

    storedFmt  = AgentPod_ReadU32(&g_AgentPod_State->clip_format);
    storedSize = AgentPod_ReadU32(&g_AgentPod_State->clip_size);
    if (storedSize == 0) {
        if (g_AgentPod_ClipCsInit) {
            EnterCriticalSection(&g_AgentPod_ClipCs);
            storedFmt = g_AgentPod_DelayedFormat;
            LeaveCriticalSection(&g_AgentPod_ClipCs);
        }
        if (storedFmt == 0)
            return 0;
    }

    if (format == 0)
        return storedFmt;

    if (storedFmt == CF_UNICODETEXT && format == CF_UNICODETEXT)
        return CF_TEXT;
    if (storedFmt == CF_TEXT && format == CF_TEXT)
        return CF_UNICODETEXT;

    return 0;
}

/*---------------------------------------------------------------------------
 * Module Initialization & Shutdown
 *---------------------------------------------------------------------------*/

static BOOLEAN AgentPod_IsAlreadyHooked(void *addr, void **table, ULONG *count, ULONG maxCount)
{
    ULONG i;
    for (i = 0; i < *count; ++i) {
        if (table[i] == addr)
            return TRUE;
    }
    if (*count < maxCount) {
        table[*count] = addr;
        (*count)++;
    }
    return FALSE;
}

#define AGENTPOD_HOOK(proc)                                                     \
    do {                                                                        \
        void *_orig = GetProcAddress(module, #proc);                            \
        if (_orig && !AgentPod_IsAlreadyHooked(_orig, hookedAddrs, &hookedCount, 64)) { \
            void *_tramp = SbieDll_Hook(#proc, _orig, AgentPod_##proc, module); \
            if (_tramp) {                                                       \
                *(ULONG_PTR *)&__ap_##proc = (ULONG_PTR)_tramp;                 \
            }                                                                   \
        }                                                                       \
    } while (0)

/* Hook AND synchronize Sandboxie's internal __sys_<proc> trampoline so gui.c never re-enters AgentPod hooks */
#define AGENTPOD_HOOK_SYNC_SYS(proc)                                            \
    do {                                                                        \
        AGENTPOD_HOOK(proc);                                                    \
        if (__ap_##proc) {                                                      \
            *(ULONG_PTR *)&__sys_##proc = (ULONG_PTR)__ap_##proc;               \
        }                                                                       \
    } while (0)

/* Direct fallback hook when guimisc.c skipped hooking under !Gui_UseProxyService or Gui_OpenAllWinClasses */
#define AGENTPOD_HOOK_FALLBACK_SYS(proc)                                        \
    do {                                                                        \
        void *_orig = (void *)__sys_##proc;                                     \
        if (!_orig) _orig = GetProcAddress(module, #proc);                      \
        if (_orig && !AgentPod_IsAlreadyHooked(_orig, hookedAddrs, &hookedCount, 64)) { \
            void *_tramp = SbieDll_Hook(#proc, _orig, AgentPod_##proc, module); \
            if (_tramp) {                                                       \
                *(ULONG_PTR *)&__sys_##proc = (ULONG_PTR)_tramp;                \
            }                                                                   \
        }                                                                       \
    } while (0)

_FX BOOLEAN Gui_InitAgentPod(HMODULE module)
{
    WCHAR rectBuf[128];
    void *hookedAddrs[64];
    ULONG hookedCount = 0;

    /* Never hook Sandboxie internal headless services (RpcSs, DcomLaunch, etc.) */
    if (Dll_ImageType >= DLL_IMAGE_SANDBOXIE_RPCSS &&
        Dll_ImageType <= DLL_IMAGE_SANDBOXIE_SBIESVC)
        return TRUE;

    if (!SbieApi_QueryConfBool(NULL, L"AgentPod", FALSE))
        return TRUE;

    /* Idempotent InitOnce guard so repeated calls never leak handles/CS/TLS */
    if (InterlockedCompareExchange(&g_AgentPod_InitOnce, 1, 0) != 0)
        return TRUE;

    g_AgentPod_HideTaskbar = SbieApi_QueryConfBool(NULL, L"AgentPodHideTaskbar", FALSE);

    rectBuf[0] = L'\0';
    if (SbieApi_QueryConfAsIs(NULL, L"AgentPodRect", 0, rectBuf, sizeof(rectBuf)) == 0 && rectBuf[0]) {
        g_AgentPod_HasIniRect = AgentPod_ParseIniRect(rectBuf, &g_AgentPod_IniRect);
    }

    InitializeCriticalSection(&g_AgentPod_ClipCs);
    g_AgentPod_ClipCsInit = TRUE;
    g_AgentPod_FocusTlsIdx = TlsAlloc();

    if (!AgentPod_InitSharedMemory()) {
        /* Failed to open/create SHM: clean up CS/TLS and stay safely disabled */
        if (g_AgentPod_FocusTlsIdx != TLS_OUT_OF_INDEXES) {
            TlsFree(g_AgentPod_FocusTlsIdx);
            g_AgentPod_FocusTlsIdx = TLS_OUT_OF_INDEXES;
        }
        DeleteCriticalSection(&g_AgentPod_ClipCs);
        g_AgentPod_ClipCsInit = FALSE;
        return TRUE;
    }

    /* Resolve Win10+ DPI awareness helpers dynamically (safe NULL fallback on Win7/8) */
    __ap_GetThreadDpiAwarenessContext = (P_AP_GetThreadDpiAwarenessContext)
        GetProcAddress(module, "GetThreadDpiAwarenessContext");
    __ap_GetAwarenessFromDpiAwarenessContext = (P_AP_GetAwarenessFromDpiAwarenessContext)
        GetProcAddress(module, "GetAwarenessFromDpiAwarenessContext");
    __ap_SetThreadDpiAwarenessContext = (P_AP_SetThreadDpiAwarenessContext)
        GetProcAddress(module, "SetThreadDpiAwarenessContext");

    /* Install User32 hooks & synchronize the 8 __sys_* trampolines imported by gui.c */
    AGENTPOD_HOOK_SYNC_SYS(ShowWindow);
    AGENTPOD_HOOK(SetWindowPlacement);
    AGENTPOD_HOOK(DeferWindowPos);
    AGENTPOD_HOOK_SYNC_SYS(GetCursorPos);
    AGENTPOD_HOOK(GetPhysicalCursorPos);
    AGENTPOD_HOOK(GetMessagePos);
    AGENTPOD_HOOK(GetMessageA);
    AGENTPOD_HOOK(GetMessageW);
    AGENTPOD_HOOK_SYNC_SYS(PeekMessageA);
    AGENTPOD_HOOK_SYNC_SYS(PeekMessageW);
    AGENTPOD_HOOK(TrackMouseEvent);
    AGENTPOD_HOOK_SYNC_SYS(GetClipCursor);
    AGENTPOD_HOOK(GetKeyState);
    AGENTPOD_HOOK(GetAsyncKeyState);
    AGENTPOD_HOOK(GetKeyboardState);
    AGENTPOD_HOOK(keybd_event);
    AGENTPOD_HOOK(mouse_event);
    AGENTPOD_HOOK_SYNC_SYS(GetForegroundWindow);
    AGENTPOD_HOOK(GetActiveWindow);
    AGENTPOD_HOOK_SYNC_SYS(GetFocus);
    AGENTPOD_HOOK(SetFocus);
    AGENTPOD_HOOK(SetCapture);
    AGENTPOD_HOOK(GetCapture);
    AGENTPOD_HOOK(ReleaseCapture);
    AGENTPOD_HOOK(MonitorFromPoint);
    AGENTPOD_HOOK(MonitorFromRect);
    AGENTPOD_HOOK(EnumDisplayMonitors);
    AGENTPOD_HOOK(GetMonitorInfoA);
    AGENTPOD_HOOK(GetMonitorInfoW);
    AGENTPOD_HOOK(SystemParametersInfoA);
    AGENTPOD_HOOK(SystemParametersInfoW);
    AGENTPOD_HOOK(IsClipboardFormatAvailable);
    AGENTPOD_HOOK_SYNC_SYS(GetClipboardSequenceNumber);
    AGENTPOD_HOOK_SYNC_SYS(GetOpenClipboardWindow);
    AGENTPOD_HOOK_SYNC_SYS(GetClipboardOwner);
    AGENTPOD_HOOK(EnumClipboardFormats);

    /* Prevent half-hook split-brain when Gui_UseProxyService == FALSE or OpenWinClass=* */
    if (!Gui_UseProxyService) {
        AGENTPOD_HOOK_FALLBACK_SYS(OpenClipboard);
        AGENTPOD_HOOK_FALLBACK_SYS(CloseClipboard);
        AGENTPOD_HOOK_FALLBACK_SYS(EmptyClipboard);
        AGENTPOD_HOOK_FALLBACK_SYS(SetClipboardData);
        AGENTPOD_HOOK_FALLBACK_SYS(GetClipboardData);
        AGENTPOD_HOOK_FALLBACK_SYS(MonitorFromWindow);
    }
    if (Gui_OpenAllWinClasses) {
        AGENTPOD_HOOK_FALLBACK_SYS(SetCursorPos);
        AGENTPOD_HOOK_FALLBACK_SYS(ClipCursor);
        AGENTPOD_HOOK_FALLBACK_SYS(SetForegroundWindow);
        AGENTPOD_HOOK_FALLBACK_SYS(SetActiveWindow);
        AGENTPOD_HOOK_FALLBACK_SYS(BringWindowToTop);
        AGENTPOD_HOOK_FALLBACK_SYS(SwitchToThisWindow);
        AGENTPOD_HOOK_FALLBACK_SYS(MonitorFromWindow);
    }

    MemoryBarrier();
    InterlockedExchange(&g_AgentPod_Enabled, 1);
    return TRUE;
}

_FX void AgentPod_Shutdown(BOOLEAN processTerminating)
{
    if (InterlockedExchange(&g_AgentPod_Enabled, 0) == 0)
        return;

    /* During ExitProcess (lpReserved != NULL), let the OS reclaim views & handles atomically
     * so no terminating sibling thread can race on an unmapped SHM page. */
    if (processTerminating)
        return;

    if (g_AgentPod_ClipCsInit) {
        EnterCriticalSection(&g_AgentPod_ClipCs);
        AgentPod_SweepClipCacheLocked(0, TRUE);
        AgentPod_SweepOwnedGlobalsLocked();
        LeaveCriticalSection(&g_AgentPod_ClipCs);
    }

    if (g_AgentPod_ClipMutex) {
        CloseHandle(g_AgentPod_ClipMutex);
        g_AgentPod_ClipMutex = NULL;
    }

    if (g_AgentPod_State) {
        UnmapViewOfFile(g_AgentPod_State);
        g_AgentPod_State = NULL;
    }
    if (g_AgentPod_StateHandle) {
        CloseHandle(g_AgentPod_StateHandle);
        g_AgentPod_StateHandle = NULL;
    }

    if (g_AgentPod_Cfg && g_AgentPod_Cfg != &g_AgentPod_LocalCfg) {
        UnmapViewOfFile(g_AgentPod_Cfg);
    }
    g_AgentPod_Cfg = NULL;
    if (g_AgentPod_CfgHandle) {
        CloseHandle(g_AgentPod_CfgHandle);
        g_AgentPod_CfgHandle = NULL;
    }

    if (g_AgentPod_FocusTlsIdx != TLS_OUT_OF_INDEXES) {
        TlsFree(g_AgentPod_FocusTlsIdx);
        g_AgentPod_FocusTlsIdx = TLS_OUT_OF_INDEXES;
    }
    if (g_AgentPod_ClipCsInit) {
        DeleteCriticalSection(&g_AgentPod_ClipCs);
        g_AgentPod_ClipCsInit = FALSE;
    }
}

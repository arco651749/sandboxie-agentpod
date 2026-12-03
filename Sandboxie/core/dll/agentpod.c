/*
 * AgentPod Core Module for Sandboxie-Plus (SbieDll.dll)
 *
 * Provides per-sandbox:
 *   1. Virtual Monitor / Logical Tile Window Confinement
 *   2. Per-Pod Virtual Mouse, Keyboard, Focus & Capture State Machine (Shared Memory)
 *   3. Per-Pod Isolated Virtual Clipboard
 *
 * Opt-in per sandbox via Sandboxie.ini:
 *   AgentPod=y
 *   AgentPodRect=3200,-1000,1280,720          (x,y,width,height - optional if Daemon sets SHM)
 *   AgentPodHideTaskbar=n                     (optional)
 *   OpenIpcPath=*\BaseNamedObjects*\SbieAgentPod_<BoxName>
 */

#include "dll.h"
#include "gui_p.h"
#include "agentpod_shm.h"

extern P_SetWindowPos  __sys_SetWindowPos;
extern P_GetWindowLong __sys_GetWindowLongW;

/*---------------------------------------------------------------------------
 * Function Pointer Typedefs for User32 APIs newly hooked by AgentPod
 *---------------------------------------------------------------------------*/

typedef BOOL     (WINAPI *P_AP_ShowWindow)(HWND hWnd, int nCmdShow);
typedef BOOL     (WINAPI *P_AP_GetCursorPos)(LPPOINT lpPoint);
typedef BOOL     (WINAPI *P_AP_GetPhysicalCursorPos)(LPPOINT lpPoint);
typedef DWORD    (WINAPI *P_AP_GetMessagePos)(void);
typedef BOOL     (WINAPI *P_AP_GetClipCursor)(LPRECT lpRect);
typedef SHORT    (WINAPI *P_AP_GetKeyState)(int nVirtKey);
typedef SHORT    (WINAPI *P_AP_GetAsyncKeyState)(int vKey);
typedef BOOL     (WINAPI *P_AP_GetKeyboardState)(PBYTE lpKeyState);
typedef HWND     (WINAPI *P_AP_GetForegroundWindow)(void);
typedef HWND     (WINAPI *P_AP_GetActiveWindow)(void);
typedef HWND     (WINAPI *P_AP_GetFocus)(void);
typedef HWND     (WINAPI *P_AP_SetFocus)(HWND hWnd);
typedef HWND     (WINAPI *P_AP_SetCapture)(HWND hWnd);
typedef HWND     (WINAPI *P_AP_GetCapture)(void);
typedef BOOL     (WINAPI *P_AP_ReleaseCapture)(void);
typedef HMONITOR (WINAPI *P_AP_MonitorFromPoint)(POINT pt, DWORD dwFlags);
typedef HMONITOR (WINAPI *P_AP_MonitorFromRect)(LPCRECT lprc, DWORD dwFlags);
typedef BOOL     (WINAPI *P_AP_GetMonitorInfoA)(HMONITOR hMonitor, LPMONITORINFO lpmi);
typedef BOOL     (WINAPI *P_AP_GetMonitorInfoW)(HMONITOR hMonitor, LPMONITORINFO lpmi);
typedef BOOL     (WINAPI *P_AP_SystemParametersInfoA)(UINT uiAction, UINT uiParam, PVOID pvParam, UINT fWinIni);
typedef BOOL     (WINAPI *P_AP_SystemParametersInfoW)(UINT uiAction, UINT uiParam, PVOID pvParam, UINT fWinIni);
typedef BOOL     (WINAPI *P_AP_IsClipboardFormatAvailable)(UINT format);
typedef DWORD    (WINAPI *P_AP_GetClipboardSequenceNumber)(void);
typedef HWND     (WINAPI *P_AP_GetOpenClipboardWindow)(void);
typedef HWND     (WINAPI *P_AP_GetClipboardOwner)(void);
typedef UINT     (WINAPI *P_AP_EnumClipboardFormats)(UINT format);
typedef BOOL     (WINAPI *P_AP_ConvertStringSecurityDescriptorToSecurityDescriptorW)(
    LPCWSTR StringSecurityDescriptor, DWORD StringSDRevision,
    PSECURITY_DESCRIPTOR *SecurityDescriptor, PULONG SecurityDescriptorSize);

/*---------------------------------------------------------------------------
 * Trampolines (original User32 functions)
 *---------------------------------------------------------------------------*/

static P_AP_ShowWindow                  __ap_ShowWindow                  = NULL;
static P_AP_GetCursorPos                __ap_GetCursorPos                = NULL;
static P_AP_GetPhysicalCursorPos        __ap_GetPhysicalCursorPos        = NULL;
static P_AP_GetMessagePos               __ap_GetMessagePos               = NULL;
static P_AP_GetClipCursor               __ap_GetClipCursor               = NULL;
static P_AP_GetKeyState                 __ap_GetKeyState                 = NULL;
static P_AP_GetAsyncKeyState            __ap_GetAsyncKeyState            = NULL;
static P_AP_GetKeyboardState            __ap_GetKeyboardState            = NULL;
static P_AP_GetForegroundWindow         __ap_GetForegroundWindow         = NULL;
static P_AP_GetActiveWindow             __ap_GetActiveWindow             = NULL;
static P_AP_GetFocus                    __ap_GetFocus                    = NULL;
static P_AP_SetFocus                    __ap_SetFocus                    = NULL;
static P_AP_SetCapture                  __ap_SetCapture                  = NULL;
static P_AP_GetCapture                  __ap_GetCapture                  = NULL;
static P_AP_ReleaseCapture              __ap_ReleaseCapture              = NULL;
static P_AP_MonitorFromPoint            __ap_MonitorFromPoint            = NULL;
static P_AP_MonitorFromRect             __ap_MonitorFromRect             = NULL;
static P_AP_GetMonitorInfoA             __ap_GetMonitorInfoA             = NULL;
static P_AP_GetMonitorInfoW             __ap_GetMonitorInfoW             = NULL;
static P_AP_SystemParametersInfoA       __ap_SystemParametersInfoA       = NULL;
static P_AP_SystemParametersInfoW       __ap_SystemParametersInfoW       = NULL;
static P_AP_IsClipboardFormatAvailable  __ap_IsClipboardFormatAvailable  = NULL;
static P_AP_GetClipboardSequenceNumber  __ap_GetClipboardSequenceNumber  = NULL;
static P_AP_GetOpenClipboardWindow      __ap_GetOpenClipboardWindow      = NULL;
static P_AP_GetClipboardOwner           __ap_GetClipboardOwner           = NULL;
static P_AP_EnumClipboardFormats        __ap_EnumClipboardFormats        = NULL;

/*---------------------------------------------------------------------------
 * Module State
 *---------------------------------------------------------------------------*/

static BOOLEAN       g_AgentPod_Enabled         = FALSE;
static BOOLEAN       g_AgentPod_HideTaskbar     = FALSE;
static HANDLE        g_AgentPod_ShmHandle       = NULL;
static AGENTPOD_SHM *g_AgentPod_Shm             = NULL;
static RECT          g_AgentPod_IniRect         = { 0, 0, 0, 0 };
static BOOLEAN       g_AgentPod_HasIniRect      = FALSE;

/* Process-local clipboard state */
static CRITICAL_SECTION g_AgentPod_ClipCs;
static BOOLEAN          g_AgentPod_ClipCsInit   = FALSE;
static BOOLEAN          g_AgentPod_ClipOpen     = FALSE;
static HWND             g_AgentPod_ClipOpenHwnd = NULL;
static DWORD            g_AgentPod_ClipOpenTid  = 0;

#define AP_CLIP_HGLOBAL_SLOTS 8
static HGLOBAL          g_AgentPod_ClipHandles[AP_CLIP_HGLOBAL_SLOTS] = { 0 };
static ULONG            g_AgentPod_ClipHandleIdx = 0;

/* Re-entrancy guard for synthetic SetFocus notifications (Win32 TLS, no CRT _tls_index) */
static DWORD g_AgentPod_FocusTlsIdx = TLS_OUT_OF_INDEXES;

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

static BOOLEAN AgentPod_GetMonitorRect(RECT *rc)
{
    if (g_AgentPod_Shm &&
        g_AgentPod_Shm->mon_right > g_AgentPod_Shm->mon_left &&
        g_AgentPod_Shm->mon_bottom > g_AgentPod_Shm->mon_top) {
        rc->left   = g_AgentPod_Shm->mon_left;
        rc->top    = g_AgentPod_Shm->mon_top;
        rc->right  = g_AgentPod_Shm->mon_right;
        rc->bottom = g_AgentPod_Shm->mon_bottom;
        return TRUE;
    }
    if (g_AgentPod_HasIniRect) {
        *rc = g_AgentPod_IniRect;
        return TRUE;
    }
    return FALSE;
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
    if (AgentPod_GetMonitorRect(&rc) && __ap_MonitorFromRect) {
        HMONITOR hMon = __ap_MonitorFromRect(&rc, MONITOR_DEFAULTTONEAREST);
        if (hMon)
            return hMon;
    }
    if (__ap_MonitorFromPoint) {
        POINT pt = { 0, 0 };
        return __ap_MonitorFromPoint(pt, MONITOR_DEFAULTTOPRIMARY);
    }
    return NULL;
}

static void AgentPod_ClipLock(void)
{
    if (!g_AgentPod_Shm)
        return;
    ULONG spins = 0;
    while (InterlockedCompareExchange(&g_AgentPod_Shm->clip_lock, 1, 0) != 0) {
        if (++spins > 200) {
            Sleep(1);
            if (spins > 2000) {
                /* Safety break against dead process holding lock */
                InterlockedExchange(&g_AgentPod_Shm->clip_lock, 1);
                break;
            }
        } else {
            SwitchToThread();
        }
    }
}

static void AgentPod_ClipUnlock(void)
{
    if (!g_AgentPod_Shm)
        return;
    InterlockedExchange(&g_AgentPod_Shm->clip_lock, 0);
}

static HGLOBAL AgentPod_TrackClipGlobal(HGLOBAL hMem)
{
    if (!hMem)
        return NULL;
    if (g_AgentPod_ClipCsInit)
        EnterCriticalSection(&g_AgentPod_ClipCs);
    {
        ULONG idx = g_AgentPod_ClipHandleIdx % AP_CLIP_HGLOBAL_SLOTS;
        if (g_AgentPod_ClipHandles[idx]) {
            GlobalFree(g_AgentPod_ClipHandles[idx]);
        }
        g_AgentPod_ClipHandles[idx] = hMem;
        g_AgentPod_ClipHandleIdx++;
    }
    if (g_AgentPod_ClipCsInit)
        LeaveCriticalSection(&g_AgentPod_ClipCs);
    return hMem;
}

static BOOLEAN AgentPod_InitSharedMemory(void)
{
    WCHAR shmName[160];
    BOOLEAN createdNew = FALSE;
    HANDLE hMap = NULL;
    AGENTPOD_SHM *view = NULL;

    if (!Dll_BoxName || !Dll_BoxName[0])
        return FALSE;

    Sbie_snwprintf(shmName, 160, L"%s%s", AGENTPOD_SHM_PREFIX_W, Dll_BoxName);

    /* Prefer opening existing SHM created by AgentPod Daemon (with Low Integrity DACL) */
    hMap = OpenFileMappingW(FILE_MAP_ALL_ACCESS, FALSE, shmName);
    if (!hMap) {
        /* Fallback: create SHM safely without calling advapi32 under Loader Lock */
        hMap = CreateFileMappingW(
            INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE,
            0, (DWORD)sizeof(AGENTPOD_SHM), shmName);

        if (hMap && GetLastError() != ERROR_ALREADY_EXISTS)
            createdNew = TRUE;
    }

    if (!hMap)
        return FALSE;

    view = (AGENTPOD_SHM *)MapViewOfFile(hMap, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(AGENTPOD_SHM));
    if (!view) {
        CloseHandle(hMap);
        return FALSE;
    }

    if (createdNew || view->magic != AGENTPOD_SHM_MAGIC) {
        memset(view, 0, sizeof(AGENTPOD_SHM));
        view->magic   = AGENTPOD_SHM_MAGIC;
        view->version = AGENTPOD_SHM_VERSION;
        view->flags   = AGENTPOD_FLAG_ENABLED |
                        AGENTPOD_FLAG_CONFINE_MON |
                        AGENTPOD_FLAG_VIRTUAL_INPUT |
                        AGENTPOD_FLAG_VIRTUAL_CLIP;
        if (g_AgentPod_HideTaskbar)
            view->flags |= AGENTPOD_FLAG_HIDE_TASKBAR;

        if (g_AgentPod_HasIniRect) {
            view->mon_left   = g_AgentPod_IniRect.left;
            view->mon_top    = g_AgentPod_IniRect.top;
            view->mon_right  = g_AgentPod_IniRect.right;
            view->mon_bottom = g_AgentPod_IniRect.bottom;
            view->cursor_x   = (g_AgentPod_IniRect.left + g_AgentPod_IniRect.right) / 2;
            view->cursor_y   = (g_AgentPod_IniRect.top + g_AgentPod_IniRect.bottom) / 2;
            view->last_msg_x = view->cursor_x;
            view->last_msg_y = view->cursor_y;
        }
        view->clip_seq = 1;
        view->seq = 1;
    } else if (g_AgentPod_HasIniRect && view->mon_right <= view->mon_left) {
        /* Daemon left rect empty -> seed from Sandboxie.ini */
        view->mon_left   = g_AgentPod_IniRect.left;
        view->mon_top    = g_AgentPod_IniRect.top;
        view->mon_right  = g_AgentPod_IniRect.right;
        view->mon_bottom = g_AgentPod_IniRect.bottom;
    }

    g_AgentPod_ShmHandle = hMap;
    g_AgentPod_Shm       = view;
    return TRUE;
}

/*---------------------------------------------------------------------------
 * Status Accessors
 *---------------------------------------------------------------------------*/

_FX BOOLEAN AgentPod_IsEnabled(void)
{
    return (g_AgentPod_Enabled && g_AgentPod_Shm &&
            (g_AgentPod_Shm->flags & AGENTPOD_FLAG_ENABLED)) ? TRUE : FALSE;
}

_FX BOOLEAN AgentPod_IsConfineMonitorEnabled(void)
{
    return (AgentPod_IsEnabled() &&
            (g_AgentPod_Shm->flags & AGENTPOD_FLAG_CONFINE_MON)) ? TRUE : FALSE;
}

_FX BOOLEAN AgentPod_IsVirtualInputEnabled(void)
{
    return (AgentPod_IsEnabled() &&
            (g_AgentPod_Shm->flags & AGENTPOD_FLAG_VIRTUAL_INPUT)) ? TRUE : FALSE;
}

_FX BOOLEAN AgentPod_IsVirtualClipEnabled(void)
{
    return (AgentPod_IsEnabled() &&
            (g_AgentPod_Shm->flags & AGENTPOD_FLAG_VIRTUAL_CLIP)) ? TRUE : FALSE;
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

    if (!AgentPod_IsConfineMonitorEnabled())
        return;

    /* Never touch child controls or message-only windows */
    if ((dwStyle & WS_CHILD) || hWndParent == HWND_MESSAGE)
        return;

    if (pDwExStyle) {
        *pDwExStyle &= ~WS_EX_TOPMOST;
        if (g_AgentPod_HideTaskbar || (g_AgentPod_Shm->flags & AGENTPOD_FLAG_HIDE_TASKBAR)) {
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

    if (w == CW_USEDEFAULT || w <= 0)
        w = (monW > 80) ? (monW - 40) : monW;
    else if (w > monW)
        w = monW;

    if (h == CW_USEDEFAULT || h <= 0)
        h = (monH > 80) ? (monH - 40) : monH;
    else if (h > monH)
        h = monH;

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

    /* If Pod has no virtual foreground window yet (or previous was destroyed), adopt this one */
    if (g_AgentPod_Shm) {
        HWND curFg = (HWND)(ULONG_PTR)g_AgentPod_Shm->fg_hwnd;
        if (!curFg || !__sys_IsWindow(curFg)) {
            g_AgentPod_Shm->fg_hwnd     = (ULONG64)(ULONG_PTR)hWnd;
            g_AgentPod_Shm->active_hwnd = (ULONG64)(ULONG_PTR)hWnd;
            g_AgentPod_Shm->focus_hwnd  = (ULONG64)(ULONG_PTR)hWnd;
            InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->seq);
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

    if (!AgentPod_IsEnabled() || !AgentPod_IsTopLevelWindow(hWnd))
        return;

    /* Never allow sandboxed top-level windows to steal host focus or become global topmost */
    if (pFlags)
        *pFlags |= SWP_NOACTIVATE;

    if (pHwndInsertAfter && (*pHwndInsertAfter == HWND_TOPMOST))
        *pHwndInsertAfter = HWND_TOP;

    if (!AgentPod_IsConfineMonitorEnabled() || !AgentPod_GetMonitorRect(&mon))
        return;

    if (pFlags && (*pFlags & SWP_NOMOVE) && (*pFlags & SWP_NOSIZE))
        return;

    monW = mon.right - mon.left;
    monH = mon.bottom - mon.top;
    if (monW <= 0 || monH <= 0)
        return;

    cur.left = cur.top = cur.right = cur.bottom = 0;
    __sys_GetWindowRect(hWnd, &cur);

    x = (pFlags && (*pFlags & SWP_NOMOVE)) ? cur.left : *pX;
    y = (pFlags && (*pFlags & SWP_NOMOVE)) ? cur.top  : *pY;
    w = (pFlags && (*pFlags & SWP_NOSIZE)) ? (cur.right - cur.left) : *pW;
    h = (pFlags && (*pFlags & SWP_NOSIZE)) ? (cur.bottom - cur.top) : *pH;

    if (w > monW) w = monW;
    if (h > monH) h = monH;
    if (x < mon.left) x = mon.left;
    if (y < mon.top)  y = mon.top;
    if (x + w > mon.right)  x = mon.right - w;
    if (y + h > mon.bottom) y = mon.bottom - h;
    if (x < mon.left) x = mon.left;
    if (y < mon.top)  y = mon.top;

    if (!(pFlags && (*pFlags & SWP_NOMOVE))) {
        *pX = x;
        *pY = y;
    }
    if (!(pFlags && (*pFlags & SWP_NOSIZE))) {
        *pW = w;
        *pH = h;
    }
}

static BOOL WINAPI AgentPod_ShowWindow(HWND hWnd, int nCmdShow)
{
    if (!AgentPod_IsEnabled() || !AgentPod_IsTopLevelWindow(hWnd))
        return __ap_ShowWindow(hWnd, nCmdShow);

    /* Never steal real OS foreground when showing or maximizing a Pod window */
    if (nCmdShow == SW_SHOWMAXIMIZED || nCmdShow == SW_MAXIMIZE) {
        RECT mon;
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
        if (AgentPod_IsConfineMonitorEnabled() && AgentPod_GetMonitorRect(&mon)) {
            if (__sys_GetWindowRect(hWnd, &cur)) {
                int w = cur.right - cur.left;
                int h = cur.bottom - cur.top;
                int x = cur.left;
                int y = cur.top;
                if (x < mon.left || x >= mon.right || y < mon.top || y >= mon.bottom) {
                    AgentPod_AdjustMoveWindow(hWnd, &x, &y, &w, &h);
                    __sys_SetWindowPos(
                        hWnd, HWND_TOP, x, y, w, h,
                        SWP_NOACTIVATE | SWP_SHOWWINDOW);
                    AgentPod_SetForegroundWindow(hWnd);
                    return TRUE;
                }
            }
        }
        AgentPod_SetForegroundWindow(hWnd);
        return __ap_ShowWindow(hWnd, SW_SHOWNOACTIVATE);
    }

    return __ap_ShowWindow(hWnd, nCmdShow);
}

_FX HMONITOR AgentPod_MonitorFromWindow(HWND hWnd, DWORD dwFlags)
{
    HMONITOR hMon;
    (void)hWnd;
    (void)dwFlags;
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
        lpPoint->x = g_AgentPod_Shm->cursor_x;
        lpPoint->y = g_AgentPod_Shm->cursor_y;
        return TRUE;
    }
    return __ap_GetCursorPos(lpPoint);
}

static BOOL WINAPI AgentPod_GetPhysicalCursorPos(LPPOINT lpPoint)
{
    if (AgentPod_IsVirtualInputEnabled() && lpPoint) {
        lpPoint->x = g_AgentPod_Shm->cursor_x;
        lpPoint->y = g_AgentPod_Shm->cursor_y;
        return TRUE;
    }
    return __ap_GetPhysicalCursorPos(lpPoint);
}

_FX BOOL AgentPod_SetCursorPos(int x, int y)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        RECT mon;
        if (AgentPod_IsConfineMonitorEnabled() && AgentPod_GetMonitorRect(&mon)) {
            if (x < mon.left) x = mon.left;
            if (x >= mon.right) x = mon.right - 1;
            if (y < mon.top) y = mon.top;
            if (y >= mon.bottom) y = mon.bottom - 1;
        }
        g_AgentPod_Shm->cursor_x   = x;
        g_AgentPod_Shm->cursor_y   = y;
        g_AgentPod_Shm->last_msg_x = x;
        g_AgentPod_Shm->last_msg_y = y;
        InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->seq);
        return TRUE;
    }
    return __sys_SetCursorPos(x, y);
}

static DWORD WINAPI AgentPod_GetMessagePos(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        SHORT x = (SHORT)g_AgentPod_Shm->last_msg_x;
        SHORT y = (SHORT)g_AgentPod_Shm->last_msg_y;
        return (DWORD)MAKELPARAM((USHORT)x, (USHORT)y);
    }
    return __ap_GetMessagePos();
}

_FX BOOL AgentPod_ClipCursor(const RECT *lpRect)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        if (lpRect) {
            g_AgentPod_Shm->clip_left      = lpRect->left;
            g_AgentPod_Shm->clip_top       = lpRect->top;
            g_AgentPod_Shm->clip_right     = lpRect->right;
            g_AgentPod_Shm->clip_bottom    = lpRect->bottom;
            g_AgentPod_Shm->cursor_clipped = 1;
        } else {
            g_AgentPod_Shm->cursor_clipped = 0;
        }
        return TRUE;
    }
    return __sys_ClipCursor(lpRect);
}

static BOOL WINAPI AgentPod_GetClipCursor(LPRECT lpRect)
{
    if (AgentPod_IsVirtualInputEnabled() && lpRect) {
        if (g_AgentPod_Shm->cursor_clipped) {
            lpRect->left   = g_AgentPod_Shm->clip_left;
            lpRect->top    = g_AgentPod_Shm->clip_top;
            lpRect->right  = g_AgentPod_Shm->clip_right;
            lpRect->bottom = g_AgentPod_Shm->clip_bottom;
            return TRUE;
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
            UCHAR s = g_AgentPod_Shm->key_state[nVirtKey];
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
            UCHAR s = g_AgentPod_Shm->key_state[vKey];
            UCHAR latched = g_AgentPod_Shm->key_pressed_since[vKey];
            if (latched)
                g_AgentPod_Shm->key_pressed_since[vKey] = 0;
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
        memcpy(lpKeyState, (const void *)g_AgentPod_Shm->key_state, 256);
        return TRUE;
    }
    return __ap_GetKeyboardState(lpKeyState);
}

static HWND WINAPI AgentPod_GetForegroundWindow(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND fg = (HWND)(ULONG_PTR)g_AgentPod_Shm->fg_hwnd;
        if (fg && __sys_IsWindow(fg))
            return fg;
        fg = (HWND)(ULONG_PTR)g_AgentPod_Shm->active_hwnd;
        if (fg && __sys_IsWindow(fg))
            return fg;
    }
    return __ap_GetForegroundWindow();
}

static HWND WINAPI AgentPod_GetActiveWindow(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND act = (HWND)(ULONG_PTR)g_AgentPod_Shm->active_hwnd;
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
        HWND foc = (HWND)(ULONG_PTR)g_AgentPod_Shm->focus_hwnd;
        if (foc && __sys_IsWindow(foc) && __sys_GetWindowThreadProcessId(foc, NULL) == tid)
            return foc;
        foc = (HWND)(ULONG_PTR)g_AgentPod_Shm->active_hwnd;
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
        HWND prev = (HWND)(ULONG_PTR)g_AgentPod_Shm->focus_hwnd;

        if (hWnd && (!__sys_IsWindow(hWnd) || __sys_GetWindowThreadProcessId(hWnd, NULL) != tid)) {
            SetLastError(ERROR_INVALID_WINDOW_HANDLE);
            return NULL;
        }

        g_AgentPod_Shm->focus_hwnd = (ULONG64)(ULONG_PTR)hWnd;
        InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->seq);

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
        g_AgentPod_Shm->fg_hwnd     = (ULONG64)(ULONG_PTR)hWnd;
        g_AgentPod_Shm->active_hwnd = (ULONG64)(ULONG_PTR)hWnd;
        InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->seq);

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
        HWND prev = (HWND)(ULONG_PTR)g_AgentPod_Shm->active_hwnd;
        if (hWnd && __sys_IsWindow(hWnd)) {
            g_AgentPod_Shm->active_hwnd = (ULONG64)(ULONG_PTR)hWnd;
            g_AgentPod_Shm->fg_hwnd     = (ULONG64)(ULONG_PTR)hWnd;
            InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->seq);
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
    (void)fAlt;
    if (AgentPod_IsVirtualInputEnabled()) {
        AgentPod_SetForegroundWindow(hWnd);
        return;
    }
    __sys_SwitchToThisWindow(hWnd, fAlt);
}

static HWND WINAPI AgentPod_SetCapture(HWND hWnd)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND prev = (HWND)(ULONG_PTR)g_AgentPod_Shm->capture_hwnd;
        g_AgentPod_Shm->capture_hwnd = (ULONG64)(ULONG_PTR)hWnd;
        InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->seq);
        return (prev && __sys_IsWindow(prev)) ? prev : NULL;
    }
    return __ap_SetCapture(hWnd);
}

static HWND WINAPI AgentPod_GetCapture(void)
{
    if (AgentPod_IsVirtualInputEnabled()) {
        HWND cap = (HWND)(ULONG_PTR)g_AgentPod_Shm->capture_hwnd;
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
        HWND prev = (HWND)(ULONG_PTR)g_AgentPod_Shm->capture_hwnd;
        if (prev && __sys_IsWindow(prev) &&
            __sys_GetWindowThreadProcessId(prev, NULL) == GetCurrentThreadId()) {
            g_AgentPod_Shm->capture_hwnd = 0;
            InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->seq);
        }
        return TRUE;
    }
    return __ap_ReleaseCapture();
}

/*---------------------------------------------------------------------------
 * 3. Pod-Scoped Virtual Clipboard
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
    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_CloseClipboard();

    if (g_AgentPod_ClipCsInit)
        EnterCriticalSection(&g_AgentPod_ClipCs);

    g_AgentPod_ClipOpen     = FALSE;
    g_AgentPod_ClipOpenHwnd = NULL;
    g_AgentPod_ClipOpenTid  = 0;

    if (g_AgentPod_ClipCsInit)
        LeaveCriticalSection(&g_AgentPod_ClipCs);

    return TRUE;
}

_FX BOOL AgentPod_EmptyClipboard(void)
{
    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_EmptyClipboard();

    AgentPod_ClipLock();
    g_AgentPod_Shm->clip_format     = 0;
    g_AgentPod_Shm->clip_size       = 0;
    g_AgentPod_Shm->clip_owner_hwnd = (ULONG64)(ULONG_PTR)g_AgentPod_ClipOpenHwnd;
    InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->clip_seq);
    AgentPod_ClipUnlock();

    return TRUE;
}

_FX HANDLE AgentPod_SetClipboardData(UINT uFormat, HANDLE hMem)
{
    SIZE_T sz;
    void *ptr;
    BOOLEAN isTextFmt;

    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_SetClipboardData(uFormat, hMem);

    isTextFmt = (uFormat == CF_UNICODETEXT || uFormat == CF_TEXT || uFormat == CF_OEMTEXT);

    /* OLE / Firefox Delayed Rendering: hMem == NULL means app expects WM_RENDERFORMAT */
    if (!hMem) {
        if (isTextFmt && g_AgentPod_ClipOpenHwnd && __sys_SendMessageW) {
            /* Mark pending format; ask owner to render immediately if possible */
            __sys_SendMessageW(g_AgentPod_ClipOpenHwnd, WM_RENDERFORMAT, (WPARAM)uFormat, 0);
        }
        return NULL;
    }

    sz = GlobalSize(hMem);
    if (sz == 0)
        return NULL;
    if (sz > AGENTPOD_CLIP_MAX_BYTES)
        sz = AGENTPOD_CLIP_MAX_BYTES;

    ptr = GlobalLock(hMem);
    if (!ptr)
        return NULL;

    AgentPod_ClipLock();
    /* Only let text formats write into the Pod clipboard slot if it already holds text,
     * preventing OlePrivateData / DataObject binary blobs from clobbering text! */
    if (isTextFmt) {
        if (g_AgentPod_Shm->clip_format != CF_UNICODETEXT ||
            uFormat == CF_UNICODETEXT ||
            g_AgentPod_Shm->clip_size == 0) {
            memcpy(g_AgentPod_Shm->clip_data, ptr, sz);
            g_AgentPod_Shm->clip_format     = uFormat;
            g_AgentPod_Shm->clip_size       = (ULONG)sz;
            g_AgentPod_Shm->clip_owner_hwnd = (ULONG64)(ULONG_PTR)g_AgentPod_ClipOpenHwnd;
            InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->clip_seq);
        }
    } else if (g_AgentPod_Shm->clip_size == 0 && (uFormat == CF_DIB || uFormat == CF_DIBV5)) {
        memcpy(g_AgentPod_Shm->clip_data, ptr, sz);
        g_AgentPod_Shm->clip_format     = uFormat;
        g_AgentPod_Shm->clip_size       = (ULONG)sz;
        g_AgentPod_Shm->clip_owner_hwnd = (ULONG64)(ULONG_PTR)g_AgentPod_ClipOpenHwnd;
        InterlockedIncrement((volatile LONG *)&g_AgentPod_Shm->clip_seq);
    }
    AgentPod_ClipUnlock();

    GlobalUnlock(hMem);
    return hMem;
}

_FX HANDLE AgentPod_GetClipboardData(UINT uFormat)
{
    HGLOBAL hRet = NULL;
    UINT storedFmt;
    ULONG storedSize;

    if (!AgentPod_IsVirtualClipEnabled())
        return __sys_GetClipboardData(uFormat);

    AgentPod_ClipLock();
    storedFmt  = g_AgentPod_Shm->clip_format;
    storedSize = g_AgentPod_Shm->clip_size;

    if (storedSize > 0 && storedSize <= AGENTPOD_CLIP_MAX_BYTES) {
        if (uFormat == storedFmt) {
            hRet = GlobalAlloc(GMEM_MOVEABLE, storedSize);
            if (hRet) {
                void *dst = GlobalLock(hRet);
                if (dst) {
                    memcpy(dst, g_AgentPod_Shm->clip_data, storedSize);
                    GlobalUnlock(hRet);
                }
            }
        } else if (uFormat == CF_UNICODETEXT && (storedFmt == CF_TEXT || storedFmt == CF_OEMTEXT)) {
            UINT cp = (storedFmt == CF_OEMTEXT) ? CP_OEMCP : CP_ACP;
            int wlen = MultiByteToWideChar(cp, 0, (const char *)g_AgentPod_Shm->clip_data, (int)storedSize, NULL, 0);
            if (wlen > 0) {
                hRet = GlobalAlloc(GMEM_MOVEABLE, (SIZE_T)(wlen + 1) * sizeof(WCHAR));
                if (hRet) {
                    WCHAR *dst = (WCHAR *)GlobalLock(hRet);
                    if (dst) {
                        int n = MultiByteToWideChar(cp, 0, (const char *)g_AgentPod_Shm->clip_data, (int)storedSize, dst, wlen);
                        dst[n] = L'\0';
                        GlobalUnlock(hRet);
                    }
                }
            }
        } else if ((uFormat == CF_TEXT || uFormat == CF_OEMTEXT) && storedFmt == CF_UNICODETEXT) {
            UINT cp = (uFormat == CF_OEMTEXT) ? CP_OEMCP : CP_ACP;
            int wchars = (int)(storedSize / sizeof(WCHAR));
            int alen = WideCharToMultiByte(cp, 0, (const WCHAR *)g_AgentPod_Shm->clip_data, wchars, NULL, 0, NULL, NULL);
            if (alen > 0) {
                hRet = GlobalAlloc(GMEM_MOVEABLE, (SIZE_T)(alen + 1));
                if (hRet) {
                    char *dst = (char *)GlobalLock(hRet);
                    if (dst) {
                        int n = WideCharToMultiByte(cp, 0, (const WCHAR *)g_AgentPod_Shm->clip_data, wchars, dst, alen, NULL, NULL);
                        dst[n] = '\0';
                        GlobalUnlock(hRet);
                    }
                }
            }
        }
    }
    AgentPod_ClipUnlock();

    return AgentPod_TrackClipGlobal(hRet);
}

static BOOL WINAPI AgentPod_IsClipboardFormatAvailable(UINT format)
{
    UINT storedFmt;
    ULONG storedSize;

    if (!AgentPod_IsVirtualClipEnabled())
        return __ap_IsClipboardFormatAvailable(format);

    storedFmt  = g_AgentPod_Shm->clip_format;
    storedSize = g_AgentPod_Shm->clip_size;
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
        return (DWORD)g_AgentPod_Shm->clip_seq;
    return __ap_GetClipboardSequenceNumber();
}

static HWND WINAPI AgentPod_GetOpenClipboardWindow(void)
{
    if (AgentPod_IsVirtualClipEnabled())
        return g_AgentPod_ClipOpen ? g_AgentPod_ClipOpenHwnd : NULL;
    return __ap_GetOpenClipboardWindow();
}

static HWND WINAPI AgentPod_GetClipboardOwner(void)
{
    if (AgentPod_IsVirtualClipEnabled())
        return (HWND)(ULONG_PTR)g_AgentPod_Shm->clip_owner_hwnd;
    return __ap_GetClipboardOwner();
}

static UINT WINAPI AgentPod_EnumClipboardFormats(UINT format)
{
    UINT storedFmt;
    ULONG storedSize;

    if (!AgentPod_IsVirtualClipEnabled())
        return __ap_EnumClipboardFormats(format);

    storedFmt  = g_AgentPod_Shm->clip_format;
    storedSize = g_AgentPod_Shm->clip_size;
    if (storedSize == 0)
        return 0;

    if (format == 0)
        return storedFmt;

    if (storedFmt == CF_UNICODETEXT && format == CF_UNICODETEXT)
        return CF_TEXT;
    if (storedFmt == CF_TEXT && format == CF_TEXT)
        return CF_UNICODETEXT;

    return 0;
}

/*---------------------------------------------------------------------------
 * Module Initialization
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

    g_AgentPod_HideTaskbar = SbieApi_QueryConfBool(NULL, L"AgentPodHideTaskbar", FALSE);

    rectBuf[0] = L'\0';
    if (SbieApi_QueryConfAsIs(NULL, L"AgentPodRect", 0, rectBuf, sizeof(rectBuf)) == 0 && rectBuf[0]) {
        g_AgentPod_HasIniRect = AgentPod_ParseIniRect(rectBuf, &g_AgentPod_IniRect);
    }

    InitializeCriticalSection(&g_AgentPod_ClipCs);
    g_AgentPod_ClipCsInit = TRUE;
    g_AgentPod_FocusTlsIdx = TlsAlloc();

    if (!AgentPod_InitSharedMemory()) {
        /* Failed to open/create SHM: stay safely disabled rather than crashing app */
        return TRUE;
    }

    /* Install User32 hooks not already hooked by gui.c / guimisc.c */
    AGENTPOD_HOOK(ShowWindow);
    AGENTPOD_HOOK(GetCursorPos);
    AGENTPOD_HOOK(GetPhysicalCursorPos);
    AGENTPOD_HOOK(GetMessagePos);
    AGENTPOD_HOOK(GetClipCursor);
    AGENTPOD_HOOK(GetKeyState);
    AGENTPOD_HOOK(GetAsyncKeyState);
    AGENTPOD_HOOK(GetKeyboardState);
    AGENTPOD_HOOK(GetForegroundWindow);
    AGENTPOD_HOOK(GetActiveWindow);
    AGENTPOD_HOOK(GetFocus);
    AGENTPOD_HOOK(SetFocus);
    AGENTPOD_HOOK(SetCapture);
    AGENTPOD_HOOK(GetCapture);
    AGENTPOD_HOOK(ReleaseCapture);
    AGENTPOD_HOOK(MonitorFromPoint);
    AGENTPOD_HOOK(MonitorFromRect);
    AGENTPOD_HOOK(GetMonitorInfoA);
    AGENTPOD_HOOK(GetMonitorInfoW);
    AGENTPOD_HOOK(SystemParametersInfoA);
    AGENTPOD_HOOK(SystemParametersInfoW);
    AGENTPOD_HOOK(IsClipboardFormatAvailable);
    AGENTPOD_HOOK(GetClipboardSequenceNumber);
    AGENTPOD_HOOK(GetOpenClipboardWindow);
    AGENTPOD_HOOK(GetClipboardOwner);
    AGENTPOD_HOOK(EnumClipboardFormats);

    g_AgentPod_Enabled = TRUE;
    return TRUE;
}

/*
 * AgentPod Shared Memory & Core Virtual HID / Monitor Confinement Header
 *
 * Designed for Multi-Agent isolated Windows GUI workspaces on top of Sandboxie-Plus.
 * Fixed-width ABI layout shared between SbieDll.dll (C) and AgentPod Daemon (Rust / Python).
 */

#ifndef _MY_AGENTPOD_SHM_H
#define _MY_AGENTPOD_SHM_H

#include <windows.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AGENTPOD_SHM_MAGIC          0x444F5041u /* 'APOD' */
#define AGENTPOD_SHM_VERSION        1u

#define AGENTPOD_FLAG_ENABLED       0x00000001u
#define AGENTPOD_FLAG_CONFINE_MON   0x00000002u
#define AGENTPOD_FLAG_VIRTUAL_INPUT 0x00000004u
#define AGENTPOD_FLAG_VIRTUAL_CLIP  0x00000008u
#define AGENTPOD_FLAG_HIDE_TASKBAR  0x00000010u

#define AGENTPOD_CLIP_MAX_BYTES     (1024u * 1024u) /* 1 MiB per Pod */
#define AGENTPOD_SHM_PREFIX_W       L"Local\\SbieAgentPod_"

#pragma pack(push, 8)
typedef struct _AGENTPOD_SHM {
    ULONG    magic;                 /* AGENTPOD_SHM_MAGIC */
    ULONG    version;               /* AGENTPOD_SHM_VERSION */
    ULONG    flags;                 /* AGENTPOD_FLAG_* bitmask */
    volatile ULONG seq;             /* monotonic state sequence */

    /* Assigned Virtual Monitor or Logical Tile Slot rect (virtual desktop coords) */
    LONG     mon_left;
    LONG     mon_top;
    LONG     mon_right;
    LONG     mon_bottom;

    /* Virtual cursor & message position (virtual desktop coords) */
    volatile LONG  cursor_x;
    volatile LONG  cursor_y;
    volatile LONG  last_msg_x;
    volatile LONG  last_msg_y;
    volatile ULONG cursor_clipped;
    LONG     clip_left;
    LONG     clip_top;
    LONG     clip_right;
    LONG     clip_bottom;

    /* Virtual focus & capture HWNDs (stored as ULONG64 for 32/64-bit ABI safety) */
    volatile ULONG64 fg_hwnd;
    volatile ULONG64 active_hwnd;
    volatile ULONG64 focus_hwnd;
    volatile ULONG64 capture_hwnd;

    /* Virtual keyboard & mouse button states (Win32 VK 0..255)
     * bit 7 (0x80) = key currently down
     * bit 0 (0x01) = key toggled (CapsLock / NumLock)
     */
    volatile UCHAR key_state[256];
    volatile UCHAR key_pressed_since[256];

    /* Pod-scoped virtual clipboard */
    volatile LONG    clip_lock;      /* 0 = free, 1 = held */
    volatile ULONG   clip_seq;       /* monotonic clipboard sequence */
    volatile ULONG64 clip_owner_hwnd;
    volatile ULONG   clip_format;    /* CF_UNICODETEXT, CF_TEXT, CF_DIB, etc. */
    volatile ULONG   clip_size;      /* payload byte count */
    UCHAR            clip_data[AGENTPOD_CLIP_MAX_BYTES];
} AGENTPOD_SHM;
#pragma pack(pop)

/* Internal SbieDll integration entry points (called from gui.c / guimisc.c) */
BOOLEAN  Gui_InitAgentPod(HMODULE user32_module);
BOOLEAN  AgentPod_IsEnabled(void);
BOOLEAN  AgentPod_IsVirtualInputEnabled(void);
BOOLEAN  AgentPod_IsVirtualClipEnabled(void);
BOOLEAN  AgentPod_IsConfineMonitorEnabled(void);

/* Window creation & positioning confinement hooks (delegated from gui.c) */
void     AgentPod_AdjustCreateWindow(
    DWORD *pDwExStyle, DWORD dwStyle, HWND hWndParent,
    int *pX, int *pY, int *pWidth, int *pHeight);
void     AgentPod_OnWindowCreated(HWND hWnd, DWORD dwStyle, HWND hWndParent);
void     AgentPod_AdjustMoveWindow(HWND hWnd, int *pX, int *pY, int *pW, int *pH);
void     AgentPod_AdjustSetWindowPos(
    HWND hWnd, HWND *pHwndInsertAfter,
    int *pX, int *pY, int *pW, int *pH, UINT *pFlags);

/* Cursor, focus, monitor hooks (delegated from guimisc.c) */
BOOL     AgentPod_SetCursorPos(int x, int y);
BOOL     AgentPod_ClipCursor(const RECT *lpRect);
BOOL     AgentPod_SetForegroundWindow(HWND hWnd);
HWND     AgentPod_SetActiveWindow(HWND hWnd);
BOOL     AgentPod_BringWindowToTop(HWND hWnd);
void     AgentPod_SwitchToThisWindow(HWND hWnd, BOOL fAlt);
HMONITOR AgentPod_MonitorFromWindow(HWND hWnd, DWORD dwFlags);

/* Pod-scoped virtual clipboard hooks (delegated from guimisc.c) */
BOOL     AgentPod_OpenClipboard(HWND hWndNewOwner);
BOOL     AgentPod_CloseClipboard(void);
BOOL     AgentPod_EmptyClipboard(void);
HANDLE   AgentPod_SetClipboardData(UINT uFormat, HANDLE hMem);
HANDLE   AgentPod_GetClipboardData(UINT uFormat);

#ifdef __cplusplus
}
#endif

#endif /* _MY_AGENTPOD_SHM_H */

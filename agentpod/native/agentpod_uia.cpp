/*
 * AgentPod Native UI Automation Engine (C++17 / CUIAutomation8 / CacheRequest)
 *
 * High-performance cross-sandbox UIA perception & dual-track semantic action engine:
 *   - CUIAutomation8 with 2000ms Transaction/Connection timeouts (hung sandbox apps never freeze Daemon)
 *   - Single-roundtrip IUIAutomationCacheRequest + FindAllBuildCache(TreeScope_Subtree) with
 *     provider-side interactive control filtering (automatic Chromium/Electron/Firefox Web Wrapper Skip)
 *   - Per-Pod UiaSession caching live IUIAutomationElement handles for O(1) dual-track Pattern actions:
 *       InvokePattern -> TogglePattern -> SelectionItemPattern -> ExpandCollapsePattern -> LegacyIAccessible
 *       ValuePattern::SetValue with verification for 0ms instant text fill
 *   - Returns compact UTF-8 JSON with @1..@N refs, normalized (u, v), state (value/toggle/expand/enabled),
 *     and automation_id for Visual Memory diffing & Set-of-Mark (SoM) screenshot overlays.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include <windows.h>
#include <objbase.h>
#include <oleauto.h>
#include <uiautomation.h>
#include <wrl/client.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <new>
#include <string>
#include <unordered_set>
#include <vector>

using Microsoft::WRL::ComPtr;

static constexpr int APUIA_OK            =  1;
static constexpr int APUIA_FALLBACK      =  0;
static constexpr int APUIA_ERR_INVALID   = -2;
static constexpr int APUIA_ERR_FAILED    = -3;
static constexpr int APUIA_ERR_BUF_SMALL = -4;

namespace {

struct ThreadComUia {
    bool com_inited = false;
    ComPtr<IUIAutomation> uia;

    IUIAutomation* get() {
        if (!com_inited) {
            HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
            if (SUCCEEDED(hr)) {
                com_inited = true;
            } else if (hr != RPC_E_CHANGED_MODE) {
                return nullptr;
            }
        }
        if (!uia) {
            ComPtr<IUIAutomation6> uia6;
            HRESULT hr = CoCreateInstance(
                CLSID_CUIAutomation8, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&uia6));
            if (SUCCEEDED(hr) && uia6) {
                uia6->put_TransactionTimeout(2000);
                uia6->put_ConnectionTimeout(2000);
                uia6.As(&uia);
            }
            if (!uia) {
                CoCreateInstance(
                    CLSID_CUIAutomation8, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&uia));
            }
            if (!uia) {
                CoCreateInstance(
                    CLSID_CUIAutomation, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&uia));
            }
        }
        return uia.Get();
    }

    ~ThreadComUia() {
        uia.Reset();
        if (com_inited) {
            CoUninitialize();
            com_inited = false;
        }
    }
};

thread_local ThreadComUia t_uia;

struct UiaSession {
    std::mutex mtx;
    std::vector<ComPtr<IUIAutomationElement>> elements;
};

std::string wide_to_utf8(const wchar_t* ws, int max_chars = -1) {
    if (!ws || !*ws) return {};
    int wlen = (int)wcslen(ws);
    if (max_chars > 0 && wlen > max_chars) wlen = max_chars;
    int need = WideCharToMultiByte(CP_UTF8, 0, ws, wlen, nullptr, 0, nullptr, nullptr);
    if (need <= 0) return {};
    std::string out((size_t)need, '\0');
    WideCharToMultiByte(CP_UTF8, 0, ws, wlen, out.data(), need, nullptr, nullptr);
    return out;
}

std::wstring utf8_to_wide(const char* s) {
    if (!s || !*s) return {};
    int need = MultiByteToWideChar(CP_UTF8, 0, s, -1, nullptr, 0);
    if (need <= 1) return {};
    std::wstring out((size_t)(need - 1), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s, -1, out.data(), need - 1);
    return out;
}

std::string trim_str(const std::string& s) {
    size_t a = 0;
    while (a < s.size() && (unsigned char)s[a] <= ' ') ++a;
    size_t b = s.size();
    while (b > a && (unsigned char)s[b - 1] <= ' ') --b;
    return s.substr(a, b - a);
}

std::string to_lower_ascii(std::string s) {
    for (char& c : s) {
        if (c >= 'A' && c <= 'Z') c = (char)(c + ('a' - 'A'));
    }
    return s;
}

void json_append_escaped(std::string& dst, const std::string& s) {
    dst.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"':  dst += "\\\""; break;
            case '\\': dst += "\\\\"; break;
            case '\b': dst += "\\b"; break;
            case '\f': dst += "\\f"; break;
            case '\n': dst += "\\n"; break;
            case '\r': dst += "\\r"; break;
            case '\t': dst += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", (unsigned int)c);
                    dst += buf;
                } else {
                    dst.push_back((char)c);
                }
        }
    }
    dst.push_back('"');
}

const char* control_type_name(CONTROLTYPEID ct) {
    switch (ct) {
        case UIA_ButtonControlTypeId:       return "Button";
        case UIA_EditControlTypeId:         return "Edit";
        case UIA_HyperlinkControlTypeId:    return "Hyperlink";
        case UIA_CheckBoxControlTypeId:     return "CheckBox";
        case UIA_RadioButtonControlTypeId:  return "RadioButton";
        case UIA_ComboBoxControlTypeId:     return "ComboBox";
        case UIA_MenuItemControlTypeId:     return "MenuItem";
        case UIA_TabItemControlTypeId:      return "TabItem";
        case UIA_ListItemControlTypeId:     return "ListItem";
        case UIA_TreeItemControlTypeId:     return "TreeItem";
        case UIA_SliderControlTypeId:       return "Slider";
        case UIA_SpinnerControlTypeId:      return "Spinner";
        case UIA_SplitButtonControlTypeId:  return "SplitButton";
        case UIA_DataItemControlTypeId:     return "DataItem";
        case UIA_DocumentControlTypeId:     return "Document";
        case UIA_TextControlTypeId:         return "Text";
        case UIA_ImageControlTypeId:        return "Image";
        case UIA_CustomControlTypeId:       return "Custom";
        default:                            return "Control";
    }
}

bool build_cache_request(IUIAutomation* uia, ComPtr<IUIAutomationCacheRequest>& req) {
    if (FAILED(uia->CreateCacheRequest(&req)) || !req) return false;
    req->AddProperty(UIA_ControlTypePropertyId);
    req->AddProperty(UIA_NamePropertyId);
    req->AddProperty(UIA_AutomationIdPropertyId);
    req->AddProperty(UIA_BoundingRectanglePropertyId);
    req->AddProperty(UIA_IsEnabledPropertyId);
    req->AddProperty(UIA_IsOffscreenPropertyId);
    req->AddProperty(UIA_ValueValuePropertyId);
    req->AddProperty(UIA_IsTogglePatternAvailablePropertyId);
    req->AddProperty(UIA_ToggleToggleStatePropertyId);
    req->AddProperty(UIA_IsExpandCollapsePatternAvailablePropertyId);
    req->AddProperty(UIA_ExpandCollapseExpandCollapseStatePropertyId);
    req->AddProperty(UIA_IsSelectionItemPatternAvailablePropertyId);
    req->AddProperty(UIA_SelectionItemIsSelectedPropertyId);
    req->put_AutomationElementMode(AutomationElementMode_Full);
    return true;
}

bool build_interactive_condition(IUIAutomation* uia, bool include_text, ComPtr<IUIAutomationCondition>& outCond) {
    static const CONTROLTYPEID kBaseTypes[] = {
        UIA_ButtonControlTypeId,
        UIA_EditControlTypeId,
        UIA_HyperlinkControlTypeId,
        UIA_CheckBoxControlTypeId,
        UIA_RadioButtonControlTypeId,
        UIA_ComboBoxControlTypeId,
        UIA_MenuItemControlTypeId,
        UIA_TabItemControlTypeId,
        UIA_ListItemControlTypeId,
        UIA_TreeItemControlTypeId,
        UIA_SliderControlTypeId,
        UIA_SpinnerControlTypeId,
        UIA_SplitButtonControlTypeId,
        UIA_DataItemControlTypeId,
    };

    std::vector<ComPtr<IUIAutomationCondition>> conds;
    conds.reserve(ARRAYSIZE(kBaseTypes) + 2);

    auto add_type = [&](CONTROLTYPEID ct) {
        VARIANT v;
        VariantInit(&v);
        v.vt = VT_I4;
        v.lVal = (LONG)ct;
        ComPtr<IUIAutomationCondition> c;
        if (SUCCEEDED(uia->CreatePropertyCondition(UIA_ControlTypePropertyId, v, &c)) && c) {
            conds.push_back(c);
        }
    };

    for (CONTROLTYPEID ct : kBaseTypes) add_type(ct);
    if (include_text) {
        add_type(UIA_TextControlTypeId);
        add_type(UIA_DocumentControlTypeId);
    }

    if (conds.empty()) return false;
    std::vector<IUIAutomationCondition*> raw;
    raw.reserve(conds.size());
    for (auto& c : conds) raw.push_back(c.Get());

    ComPtr<IUIAutomationCondition> typeOr;
    if (FAILED(uia->CreateOrConditionFromNativeArray(raw.data(), (int)raw.size(), &typeOr)) || !typeOr) {
        return false;
    }

    // Filter out offscreen elements right inside the provider for massive speedup on long web pages
    VARIANT vFalse;
    VariantInit(&vFalse);
    vFalse.vt = VT_BOOL;
    vFalse.boolVal = VARIANT_FALSE;
    ComPtr<IUIAutomationCondition> notOffscreen;
    if (SUCCEEDED(uia->CreatePropertyCondition(UIA_IsOffscreenPropertyId, vFalse, &notOffscreen)) && notOffscreen) {
        if (SUCCEEDED(uia->CreateAndCondition(typeOr.Get(), notOffscreen.Get(), &outCond)) && outCond) {
            return true;
        }
    }
    outCond = typeOr;
    return true;
}

std::string get_cached_bstr_utf8(IUIAutomationElement* el, PROPERTYID prop_id, int max_chars = 120) {
    VARIANT v;
    VariantInit(&v);
    if (FAILED(el->GetCachedPropertyValue(prop_id, &v))) return {};
    std::string out;
    if (v.vt == VT_BSTR && v.bstrVal) {
        out = trim_str(wide_to_utf8(v.bstrVal, max_chars));
    }
    VariantClear(&v);
    return out;
}

bool get_cached_int(IUIAutomationElement* el, PROPERTYID prop_id, int& out_val) {
    VARIANT v;
    VariantInit(&v);
    if (FAILED(el->GetCachedPropertyValue(prop_id, &v))) return false;
    bool ok = false;
    if (v.vt == VT_I4) {
        out_val = (int)v.lVal;
        ok = true;
    }
    VariantClear(&v);
    return ok;
}

bool get_cached_bool(IUIAutomationElement* el, PROPERTYID prop_id, bool& out_val) {
    VARIANT v;
    VariantInit(&v);
    if (FAILED(el->GetCachedPropertyValue(prop_id, &v))) return false;
    bool ok = false;
    if (v.vt == VT_BOOL) {
        out_val = (v.boolVal != VARIANT_FALSE);
        ok = true;
    }
    VariantClear(&v);
    return ok;
}

void write_cstr(char* dst, int cap, const char* src) {
    if (!dst || cap <= 0) return;
    if (!src) {
        dst[0] = '\0';
        return;
    }
    std::snprintf(dst, (size_t)cap, "%s", src);
}

void ensure_input_desktop() {
    HDESK hDesk = OpenInputDesktop(0, FALSE, DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP);
    if (!hDesk) hDesk = OpenInputDesktop(0, FALSE, GENERIC_READ);
    if (hDesk) {
        SetThreadDesktop(hDesk);
        CloseDesktop(hDesk);
    }
}

} // namespace

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(hinst);
    }
    return TRUE;
}

extern "C" {

__declspec(dllexport) void* __stdcall uia_session_create() {
    try {
        return new (std::nothrow) UiaSession();
    } catch (...) {
        return nullptr;
    }
}

__declspec(dllexport) void __stdcall uia_session_destroy(void* handle) {
    try {
        if (!handle) return;
        auto* sess = static_cast<UiaSession*>(handle);
        delete sess;
    } catch (...) {}
}

__declspec(dllexport) int __stdcall uia_snapshot_json(
    void* handle,
    uint64_t root_hwnd_u64,
    int mon_x,
    int mon_y,
    int mon_w,
    int mon_h,
    const char* filter_utf8,
    int max_elements,
    int include_text,
    char* out_json,
    int out_cap,
    int* out_len
) {
    try {
        if (out_len) *out_len = 0;
        if (!handle || !root_hwnd_u64 || mon_w <= 0 || mon_h <= 0 || !out_len) {
            return APUIA_ERR_INVALID;
        }
        ensure_input_desktop();

        IUIAutomation* uia = t_uia.get();
        if (!uia) return APUIA_ERR_FAILED;

        HWND hwnd = (HWND)(uintptr_t)root_hwnd_u64;
        if (!IsWindow(hwnd)) return APUIA_ERR_INVALID;

        ComPtr<IUIAutomationElement> root;
        if (FAILED(uia->ElementFromHandle(hwnd, &root)) || !root) {
            return APUIA_ERR_FAILED;
        }

        ComPtr<IUIAutomationCacheRequest> cacheReq;
        ComPtr<IUIAutomationCondition> cond;
        if (!build_cache_request(uia, cacheReq) ||
            !build_interactive_condition(uia, include_text != 0, cond)) {
            return APUIA_ERR_FAILED;
        }

        ULONGLONG t0 = GetTickCount64();
        ComPtr<IUIAutomationElementArray> found;
        HRESULT hr = root->FindAllBuildCache(TreeScope_Subtree, cond.Get(), cacheReq.Get(), &found);
        ULONGLONG elapsed_ms = GetTickCount64() - t0;
        if (FAILED(hr) || !found) {
            return APUIA_ERR_FAILED;
        }

        int total_found = 0;
        found->get_Length(&total_found);

        std::string filt = filter_utf8 ? to_lower_ascii(trim_str(filter_utf8)) : std::string();
        int limit = std::max(1, std::min(500, max_elements > 0 ? max_elements : 250));

        struct CandidateItem {
            ComPtr<IUIAutomationElement> el;
            CONTROLTYPEID ct = 0;
            const char* tname = "Control";
            std::string name;
            std::string aid;
            std::string val;
            RECT rc{};
            double u = 0.0;
            double v = 0.0;
            bool enabled = true;
            int toggle_state = -1;
            int expand_state = -1;
            bool has_selected = false;
            bool is_selected = false;
        };

        std::vector<CandidateItem> candidates;
        candidates.reserve((size_t)std::min(limit * 2, std::max(32, total_found)));
        std::unordered_set<std::string> seen_keys;
        seen_keys.reserve(256);

        for (int i = 0; i < total_found && (int)candidates.size() < limit * 2; ++i) {
            ComPtr<IUIAutomationElement> el;
            if (FAILED(found->GetElement(i, &el)) || !el) continue;

            BOOL is_off = FALSE;
            if (SUCCEEDED(el->get_CachedIsOffscreen(&is_off)) && is_off) continue;

            RECT rc{};
            if (FAILED(el->get_CachedBoundingRectangle(&rc))) continue;
            int w = rc.right - rc.left;
            int h = rc.bottom - rc.top;
            if (w <= 1 || h <= 1) continue;

            double cx = (rc.left + rc.right) * 0.5;
            double cy = (rc.top + rc.bottom) * 0.5;
            double u = (cx - (double)mon_x) / (double)mon_w;
            double v = (cy - (double)mon_y) / (double)mon_h;
            if (u < 0.0 || u > 1.0 || v < 0.0 || v > 1.0) continue;

            CONTROLTYPEID ct = 0;
            el->get_CachedControlType(&ct);
            const char* tname = control_type_name(ct);

            std::string name = get_cached_bstr_utf8(el.Get(), UIA_NamePropertyId, 120);
            std::string aid  = get_cached_bstr_utf8(el.Get(), UIA_AutomationIdPropertyId, 80);
            std::string val  = get_cached_bstr_utf8(el.Get(), UIA_ValueValuePropertyId, 120);

            // Skip completely anonymous non-input items unless they have a value or automation_id
            bool is_input = (ct == UIA_EditControlTypeId || ct == UIA_ComboBoxControlTypeId ||
                             ct == UIA_CheckBoxControlTypeId || ct == UIA_RadioButtonControlTypeId ||
                             ct == UIA_SliderControlTypeId);
            if (name.empty() && aid.empty() && val.empty() && !is_input) continue;

            if (!filt.empty()) {
                std::string nl = to_lower_ascii(name);
                std::string tl = to_lower_ascii(tname);
                std::string al = to_lower_ascii(aid);
                std::string vl = to_lower_ascii(val);
                if (nl.find(filt) == std::string::npos &&
                    tl.find(filt) == std::string::npos &&
                    al.find(filt) == std::string::npos &&
                    vl.find(filt) == std::string::npos) {
                    continue;
                }
            }

            char dkey[256];
            std::snprintf(
                dkey, sizeof(dkey), "%d|%d|%d|%.60s",
                (int)ct, (int)(rc.left / 8), (int)(rc.top / 8),
                name.empty() ? aid.c_str() : name.c_str()
            );
            if (!seen_keys.insert(dkey).second) continue;

            BOOL is_en = TRUE;
            el->get_CachedIsEnabled(&is_en);

            CandidateItem item;
            item.el = el;
            item.ct = ct;
            item.tname = tname;
            item.name = std::move(name);
            item.aid = std::move(aid);
            item.val = std::move(val);
            item.rc = rc;
            item.u = u;
            item.v = v;
            item.enabled = (is_en != FALSE);

            bool has_tog_pat = false;
            if (get_cached_bool(el.Get(), UIA_IsTogglePatternAvailablePropertyId, has_tog_pat) && has_tog_pat) {
                int ts = -1;
                if (get_cached_int(el.Get(), UIA_ToggleToggleStatePropertyId, ts) && ts >= 0 && ts <= 2) {
                    item.toggle_state = ts;
                }
            }

            bool has_exp_pat = false;
            if (get_cached_bool(el.Get(), UIA_IsExpandCollapsePatternAvailablePropertyId, has_exp_pat) && has_exp_pat) {
                int es = -1;
                if (get_cached_int(el.Get(), UIA_ExpandCollapseExpandCollapseStatePropertyId, es) && es >= 0 && es <= 2) {
                    // Omit ExpandCollapseState_LeafNode (3) to save tokens
                    item.expand_state = es;
                }
            }

            bool has_sel_pat = false;
            if (get_cached_bool(el.Get(), UIA_IsSelectionItemPatternAvailablePropertyId, has_sel_pat) && has_sel_pat) {
                bool sel = false;
                if (get_cached_bool(el.Get(), UIA_SelectionItemIsSelectedPropertyId, sel)) {
                    item.has_selected = true;
                    item.is_selected = sel;
                }
            }

            candidates.push_back(std::move(item));
        }

        // Drop redundant ListItem wrappers that merely wrap an interactive Hyperlink/Button/Edit at the same rect
        auto is_same_box = [](const RECT& a, const RECT& b) {
            return std::abs(a.left - b.left) <= 14 &&
                   std::abs(a.top - b.top) <= 14 &&
                   std::abs(a.right - b.right) <= 18 &&
                   std::abs(a.bottom - b.bottom) <= 18;
        };

        std::vector<ComPtr<IUIAutomationElement>> kept_elements;
        kept_elements.reserve((size_t)std::min(limit, (int)candidates.size()));

        std::string json;
        json.reserve(16384);
        char hdr[160];
        std::snprintf(
            hdr, sizeof(hdr),
            "{\"ok\":true,\"engine\":\"native_uia8\",\"hwnd\":\"0x%llx\",\"elapsed_ms\":%llu,\"scanned\":%d,\"elements\":[",
            (unsigned long long)root_hwnd_u64,
            (unsigned long long)elapsed_ms,
            total_found
        );
        json += hdr;

        int ref_idx = 0;
        for (size_t idx = 0; idx < candidates.size() && ref_idx < limit; ++idx) {
            const auto& item = candidates[idx];
            if (item.ct == UIA_ListItemControlTypeId) {
                bool wrapped_interactive = false;
                size_t scan_lo = (idx > 6) ? (idx - 6) : 0;
                size_t scan_hi = std::min(candidates.size(), idx + 7);
                for (size_t j = scan_lo; j < scan_hi; ++j) {
                    if (j == idx) continue;
                    const auto& other = candidates[j];
                    if (other.ct != UIA_ListItemControlTypeId &&
                        (is_same_box(item.rc, other.rc) ||
                         (!item.name.empty() && item.name == other.name &&
                          std::fabs(item.u - other.u) < 0.02 && std::fabs(item.v - other.v) < 0.02))) {
                        wrapped_interactive = true;
                        break;
                    }
                }
                if (wrapped_interactive) continue;
            }

            ++ref_idx;
            kept_elements.push_back(item.el);

            if (ref_idx > 1) json.push_back(',');
            char item_head[160];
            std::snprintf(
                item_head, sizeof(item_head),
                "{\"ref\":\"@%d\",\"type\":\"%s\",\"name\":",
                ref_idx, item.tname
            );
            json += item_head;
            json_append_escaped(json, item.name);

            char coords[220];
            std::snprintf(
                coords, sizeof(coords),
                ",\"u\":%.4f,\"v\":%.4f,\"rect\":[%ld,%ld,%ld,%ld],\"enabled\":%s,\"hwnd\":\"0x%llx\"",
                item.u, item.v, item.rc.left, item.rc.top, item.rc.right, item.rc.bottom,
                item.enabled ? "true" : "false",
                (unsigned long long)root_hwnd_u64
            );
            json += coords;

            if (!item.aid.empty()) {
                json += ",\"automation_id\":";
                json_append_escaped(json, item.aid);
            }
            if (!item.val.empty()) {
                json += ",\"value\":";
                json_append_escaped(json, item.val);
            }
            if (item.toggle_state >= 0 && item.toggle_state <= 2) {
                static const char* kTog[] = { "off", "on", "indeterminate" };
                json += ",\"toggle\":\"";
                json += kTog[item.toggle_state];
                json.push_back('"');
            }
            if (item.expand_state >= 0 && item.expand_state <= 2) {
                static const char* kExp[] = { "collapsed", "expanded", "partial" };
                json += ",\"expand\":\"";
                json += kExp[item.expand_state];
                json.push_back('"');
            }
            if (item.has_selected) {
                json += item.is_selected ? ",\"selected\":true" : ",\"selected\":false";
            }
            json.push_back('}');
        }

        char tail[64];
        std::snprintf(tail, sizeof(tail), "],\"count\":%d}", ref_idx);
        json += tail;

        {
            auto* sess = static_cast<UiaSession*>(handle);
            std::lock_guard<std::mutex> lk(sess->mtx);
            sess->elements.swap(kept_elements);
        }

        *out_len = (int)json.size();
        if (!out_json || out_cap < (int)json.size()) {
            return APUIA_ERR_BUF_SMALL;
        }
        std::memcpy(out_json, json.data(), json.size());
        return APUIA_OK;
    } catch (...) {
        return APUIA_ERR_FAILED;
    }
}

__declspec(dllexport) int __stdcall uia_act_ref(
    void* handle,
    int ref_idx,
    const char* mode_utf8,
    char* out_method,
    int out_method_cap
) {
    try {
        write_cstr(out_method, out_method_cap, "");
        if (!handle || ref_idx <= 0) return APUIA_ERR_INVALID;
        ensure_input_desktop();
        if (!t_uia.get()) return APUIA_ERR_FAILED;

        ComPtr<IUIAutomationElement> el;
        {
            auto* sess = static_cast<UiaSession*>(handle);
            std::lock_guard<std::mutex> lk(sess->mtx);
            if ((size_t)(ref_idx - 1) >= sess->elements.size()) return APUIA_ERR_INVALID;
            el = sess->elements[(size_t)(ref_idx - 1)];
        }
        if (!el) return APUIA_ERR_INVALID;

        std::string mode = mode_utf8 ? to_lower_ascii(trim_str(mode_utf8)) : "auto";
        if (mode == "click") {
            write_cstr(out_method, out_method_cap, "virtual_click");
            return APUIA_FALLBACK;
        }

        if (mode == "toggle") {
            ComPtr<IUIAutomationTogglePattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_TogglePatternId, IID_PPV_ARGS(&pat))) && pat) {
                if (SUCCEEDED(pat->Toggle())) {
                    write_cstr(out_method, out_method_cap, "TogglePattern");
                    return APUIA_OK;
                }
            }
            return APUIA_FALLBACK;
        }

        if (mode == "expand" || mode == "collapse") {
            ComPtr<IUIAutomationExpandCollapsePattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_ExpandCollapsePatternId, IID_PPV_ARGS(&pat))) && pat) {
                HRESULT hr = (mode == "expand") ? pat->Expand() : pat->Collapse();
                if (SUCCEEDED(hr)) {
                    write_cstr(out_method, out_method_cap,
                               (mode == "expand") ? "ExpandCollapsePattern.Expand" : "ExpandCollapsePattern.Collapse");
                    return APUIA_OK;
                }
            }
            return APUIA_FALLBACK;
        }

        if (mode == "select") {
            ComPtr<IUIAutomationSelectionItemPattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_SelectionItemPatternId, IID_PPV_ARGS(&pat))) && pat) {
                if (SUCCEEDED(pat->Select())) {
                    write_cstr(out_method, out_method_cap, "SelectionItemPattern");
                    return APUIA_OK;
                }
            }
            return APUIA_FALLBACK;
        }

        // "auto" or "invoke": Invoke -> Toggle -> SelectionItem -> ExpandCollapse -> LegacyIAccessible
        {
            ComPtr<IUIAutomationInvokePattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_InvokePatternId, IID_PPV_ARGS(&pat))) && pat) {
                if (SUCCEEDED(pat->Invoke())) {
                    write_cstr(out_method, out_method_cap, "InvokePattern");
                    return APUIA_OK;
                }
            }
        }
        if (mode == "invoke") return APUIA_FALLBACK;

        {
            ComPtr<IUIAutomationTogglePattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_TogglePatternId, IID_PPV_ARGS(&pat))) && pat) {
                if (SUCCEEDED(pat->Toggle())) {
                    write_cstr(out_method, out_method_cap, "TogglePattern");
                    return APUIA_OK;
                }
            }
        }
        {
            ComPtr<IUIAutomationSelectionItemPattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_SelectionItemPatternId, IID_PPV_ARGS(&pat))) && pat) {
                if (SUCCEEDED(pat->Select())) {
                    write_cstr(out_method, out_method_cap, "SelectionItemPattern");
                    return APUIA_OK;
                }
            }
        }
        {
            ComPtr<IUIAutomationExpandCollapsePattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_ExpandCollapsePatternId, IID_PPV_ARGS(&pat))) && pat) {
                ExpandCollapseState st = ExpandCollapseState_Collapsed;
                pat->get_CurrentExpandCollapseState(&st);
                HRESULT hr = (st == ExpandCollapseState_Expanded) ? pat->Collapse() : pat->Expand();
                if (SUCCEEDED(hr)) {
                    write_cstr(out_method, out_method_cap, "ExpandCollapsePattern");
                    return APUIA_OK;
                }
            }
        }
        {
            ComPtr<IUIAutomationLegacyIAccessiblePattern> pat;
            if (SUCCEEDED(el->GetCurrentPatternAs(UIA_LegacyIAccessiblePatternId, IID_PPV_ARGS(&pat))) && pat) {
                if (SUCCEEDED(pat->DoDefaultAction())) {
                    write_cstr(out_method, out_method_cap, "LegacyIAccessible");
                    return APUIA_OK;
                }
            }
        }
        return APUIA_FALLBACK;
    } catch (...) {
        return APUIA_FALLBACK;
    }
}

__declspec(dllexport) int __stdcall uia_fill_ref(
    void* handle,
    int ref_idx,
    const char* text_utf8,
    char* out_method,
    int out_method_cap
) {
    try {
        write_cstr(out_method, out_method_cap, "");
        if (!handle || ref_idx <= 0 || !text_utf8) return APUIA_ERR_INVALID;
        ensure_input_desktop();
        if (!t_uia.get()) return APUIA_ERR_FAILED;

        ComPtr<IUIAutomationElement> el;
        {
            auto* sess = static_cast<UiaSession*>(handle);
            std::lock_guard<std::mutex> lk(sess->mtx);
            if ((size_t)(ref_idx - 1) >= sess->elements.size()) return APUIA_ERR_INVALID;
            el = sess->elements[(size_t)(ref_idx - 1)];
        }
        if (!el) return APUIA_ERR_INVALID;

        ComPtr<IUIAutomationValuePattern> pat;
        if (SUCCEEDED(el->GetCurrentPatternAs(UIA_ValuePatternId, IID_PPV_ARGS(&pat))) && pat) {
            BOOL ro = TRUE;
            if (SUCCEEDED(pat->get_CurrentIsReadOnly(&ro)) && !ro) {
                std::wstring wtext = utf8_to_wide(text_utf8);
                BSTR bstr = SysAllocStringLen(wtext.c_str(), (UINT)wtext.size());
                if (bstr) {
                    HRESULT hr = pat->SetValue(bstr);
                    SysFreeString(bstr);
                    if (SUCCEEDED(hr)) {
                        // Verify value actually landed (some custom web inputs accept SetValue silently without updating React state)
                        BSTR cur = nullptr;
                        bool verified = false;
                        if (SUCCEEDED(pat->get_CurrentValue(&cur)) && cur) {
                            verified = (wtext == cur);
                            SysFreeString(cur);
                        }
                        if (verified) {
                            write_cstr(out_method, out_method_cap, "ValuePattern");
                            return APUIA_OK;
                        }
                    }
                }
            }
        }
        return APUIA_FALLBACK;
    } catch (...) {
        return APUIA_FALLBACK;
    }
}

} // extern "C"

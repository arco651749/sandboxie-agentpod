// AgentPod Native DXGI Desktop Duplication + GPU Tile Crop + Zero-Copy WIC JPEG Encoder
// Zero third-party dependencies: links only Windows SDK libraries
// (d3d11.lib, dxgi.lib, windowscodecs.lib, ole32.lib, oleaut32.lib, user32.lib).
//
// Phase 2 Hardened Architecture:
// - Per-thread RAII COM initialization + thread_local IWICImagingFactory (zero cross-apartment violations)
// - Monotonic frame_seq + LastPresentTime != 0 filtering (no cursor-only black frames or wasted encodes)
// - Dedicated poll / encode split for multi-Pod 4K shared monitor producer-consumer fan-out
// - Proper ReleaseFrame ordering (release frameTex/res BEFORE ReleaseFrame via RAII guard)
// - Full GPU TDR / device-lost / session-disconnect recovery
// - High-water-mark reusable staging texture (no thrashing across different tile sizes)
// - Custom stack IStream + WritePixels zero-copy path (no 8.3MB CreateBitmapFromMemory or HGLOBAL realloc)
// - Full exception safety across extern "C" ABI + DllMain DisableThreadLibraryCalls

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <wincodec.h>
#include <wrl/client.h>
#include <objbase.h>
#include <stdint.h>
#include <string.h>
#include <limits.h>
#include <algorithm>
#include <mutex>
#include <new>

using Microsoft::WRL::ComPtr;

// Return codes
#define APDX_OK             1   // New frame captured or tile encoded
#define APDX_NO_CHANGE      0   // Timeout / cursor-only update: no pixel changes
#define APDX_ERR_LOST      -1   // DXGI access lost / device removed / reset (session reset)
#define APDX_ERR_INVALID   -2   // Invalid handle or arguments
#define APDX_ERR_FAILED    -3   // Generic DXGI / WIC error
#define APDX_ERR_BUF_SMALL -4   // Output buffer too small (required size written to *out_size)

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(hModule);
    }
    return TRUE;
}

namespace {

// Per-thread COM & WIC lifecycle guard (safe for both MTA worker threads and pre-existing STA threads)
struct ThreadComWic {
    bool should_uninit = false;
    ComPtr<IWICImagingFactory> wic;

    ThreadComWic() {
        HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        if (hr == S_OK || hr == S_FALSE) {
            should_uninit = true;
        }
        // Even if RPC_E_CHANGED_MODE (thread is already STA), creating a thread-local WIC factory is valid.
        CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&wic));
    }

    ~ThreadComWic() {
        wic.Reset();
        if (should_uninit) {
            CoUninitialize();
        }
    }
};

IWICImagingFactory* get_thread_wic() {
    thread_local ThreadComWic tls;
    return tls.wic.Get();
}

// Lightweight stack-allocated IStream writing directly into caller's output buffer (zero HGLOBAL / GlobalReAlloc / memcpy)
class BufferWriteStream final : public IStream {
public:
    BufferWriteStream(uint8_t* buf, size_t cap) : buf_(buf), cap_(cap) {}

    size_t size() const { return size_; }
    bool overflowed() const { return overflow_; }

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ISequentialStream || riid == IID_IStream) {
            *ppv = static_cast<IStream*>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }

    ULONG STDMETHODCALLTYPE AddRef() override { return 2; }
    ULONG STDMETHODCALLTYPE Release() override { return 1; }

    HRESULT STDMETHODCALLTYPE Read(void*, ULONG, ULONG* pcbRead) override {
        if (pcbRead) *pcbRead = 0;
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE Write(const void* pv, ULONG cb, ULONG* pcbWritten) override {
        if (!pv && cb > 0) return STG_E_INVALIDPOINTER;
        if (cb > 0) {
            size_t end_pos = pos_ + (size_t)cb;
            if (end_pos <= cap_) {
                memcpy(buf_ + pos_, pv, (size_t)cb);
            } else {
                overflow_ = true;
                if (pos_ < cap_) {
                    memcpy(buf_ + pos_, pv, cap_ - pos_);
                }
            }
            pos_ = end_pos;
            if (pos_ > size_) size_ = pos_;
        }
        if (pcbWritten) *pcbWritten = cb;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE Seek(LARGE_INTEGER dlibMove, DWORD dwOrigin, ULARGE_INTEGER* plibNewPosition) override {
        int64_t base = 0;
        if (dwOrigin == STREAM_SEEK_SET) base = 0;
        else if (dwOrigin == STREAM_SEEK_CUR) base = (int64_t)pos_;
        else if (dwOrigin == STREAM_SEEK_END) base = (int64_t)size_;
        else return STG_E_INVALIDFUNCTION;

        int64_t next = base + dlibMove.QuadPart;
        if (next < 0) return STG_E_INVALIDFUNCTION;
        pos_ = (size_t)next;
        if (plibNewPosition) plibNewPosition->QuadPart = (ULONGLONG)pos_;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE SetSize(ULARGE_INTEGER libNewSize) override {
        size_ = (size_t)libNewSize.QuadPart;
        if (size_ > cap_) overflow_ = true;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE CopyTo(IStream*, ULARGE_INTEGER, ULARGE_INTEGER*, ULARGE_INTEGER*) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE Commit(DWORD) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE Revert() override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE LockRegion(ULARGE_INTEGER, ULARGE_INTEGER, DWORD) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE UnlockRegion(ULARGE_INTEGER, ULARGE_INTEGER, DWORD) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE Stat(STATSTG* pstatstg, DWORD) override {
        if (!pstatstg) return STG_E_INVALIDPOINTER;
        memset(pstatstg, 0, sizeof(*pstatstg));
        pstatstg->type = STGTY_STREAM;
        pstatstg->cbSize.QuadPart = (ULONGLONG)size_;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Clone(IStream**) override { return E_NOTIMPL; }

private:
    uint8_t* buf_;
    size_t cap_;
    size_t pos_ = 0;
    size_t size_ = 0;
    bool overflow_ = false;
};

struct DxgiSession {
    std::mutex mtx;
    wchar_t device_name[64]{};
    int mon_left = 0;
    int mon_top = 0;
    int mon_width = 0;
    int mon_height = 0;
    DXGI_FORMAT tex_format = DXGI_FORMAT_B8G8R8A8_UNORM;

    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<IDXGIOutputDuplication> dupl;
    ComPtr<ID3D11Texture2D> full_tex;
    ComPtr<ID3D11Texture2D> staging;
    int staging_w = 0;
    int staging_h = 0;
    bool has_frame = false;
    uint64_t frame_seq = 0;
};

void reset_session_unlocked(DxgiSession* s) {
    s->dupl.Reset();
    s->full_tex.Reset();
    s->staging.Reset();
    s->context.Reset();
    s->device.Reset();
    s->staging_w = 0;
    s->staging_h = 0;
    s->has_frame = false;
}

void ensure_input_desktop() {
    HDESK hDesk = OpenInputDesktop(0, FALSE, DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP);
    if (!hDesk) {
        hDesk = OpenInputDesktop(0, FALSE, GENERIC_READ);
    }
    if (hDesk) {
        SetThreadDesktop(hDesk);
        CloseDesktop(hDesk);
    }
}

bool is_device_lost_hr(HRESULT hr) {
    return hr == DXGI_ERROR_ACCESS_LOST ||
           hr == DXGI_ERROR_INVALID_CALL ||
           hr == DXGI_ERROR_DEVICE_REMOVED ||
           hr == DXGI_ERROR_DEVICE_RESET ||
           hr == DXGI_ERROR_SESSION_DISCONNECTED ||
           hr == E_ACCESSDENIED;
}

bool init_duplication_unlocked(DxgiSession* s) {
    ensure_input_desktop();
    reset_session_unlocked(s);

    ComPtr<IDXGIFactory1> factory;
    if (FAILED(CreateDXGIFactory1(IID_PPV_ARGS(&factory)))) return false;

    ComPtr<IDXGIAdapter1> chosenAdapter;
    ComPtr<IDXGIOutput> chosenOutput;
    DXGI_OUTPUT_DESC chosenDesc{};

    for (UINT ai = 0; ; ++ai) {
        ComPtr<IDXGIAdapter1> adapter;
        if (factory->EnumAdapters1(ai, &adapter) == DXGI_ERROR_NOT_FOUND) break;

        for (UINT oi = 0; ; ++oi) {
            ComPtr<IDXGIOutput> output;
            if (adapter->EnumOutputs(oi, &output) == DXGI_ERROR_NOT_FOUND) break;

            DXGI_OUTPUT_DESC desc{};
            if (SUCCEEDED(output->GetDesc(&desc)) && desc.AttachedToDesktop) {
                if (_wcsicmp(desc.DeviceName, s->device_name) == 0) {
                    chosenAdapter = adapter;
                    chosenOutput = output;
                    chosenDesc = desc;
                    break;
                }
            }
        }
        if (chosenOutput) break;
    }

    if (!chosenOutput) return false;

    int mw = chosenDesc.DesktopCoordinates.right - chosenDesc.DesktopCoordinates.left;
    int mh = chosenDesc.DesktopCoordinates.bottom - chosenDesc.DesktopCoordinates.top;
    if (mw <= 0 || mh <= 0) return false;

    D3D_FEATURE_LEVEL levels[] = { D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0 };
    D3D_FEATURE_LEVEL chosenLevel = D3D_FEATURE_LEVEL_11_0;
    ComPtr<ID3D11Device> dev;
    ComPtr<ID3D11DeviceContext> ctx;
    HRESULT hr = D3D11CreateDevice(
        chosenAdapter.Get(),
        D3D_DRIVER_TYPE_UNKNOWN,
        nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT,
        levels,
        ARRAYSIZE(levels),
        D3D11_SDK_VERSION,
        &dev,
        &chosenLevel,
        &ctx
    );
    if (FAILED(hr) || !dev || !ctx) return false;

    ComPtr<IDXGIOutput1> output1;
    if (FAILED(chosenOutput.As(&output1))) return false;

    ComPtr<IDXGIOutputDuplication> dupl;
    hr = output1->DuplicateOutput(dev.Get(), &dupl);
    if (FAILED(hr) || !dupl) return false;

    DXGI_OUTDUPL_DESC duplDesc{};
    dupl->GetDesc(&duplDesc);
    UINT texW = duplDesc.ModeDesc.Width > 0 ? duplDesc.ModeDesc.Width : (UINT)mw;
    UINT texH = duplDesc.ModeDesc.Height > 0 ? duplDesc.ModeDesc.Height : (UINT)mh;
    DXGI_FORMAT texFmt = (duplDesc.ModeDesc.Format != DXGI_FORMAT_UNKNOWN)
        ? duplDesc.ModeDesc.Format
        : DXGI_FORMAT_B8G8R8A8_UNORM;

    D3D11_TEXTURE2D_DESC td{};
    td.Width = texW;
    td.Height = texH;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = texFmt;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_DEFAULT;
    ComPtr<ID3D11Texture2D> fullTex;
    if (FAILED(dev->CreateTexture2D(&td, nullptr, &fullTex)) || !fullTex) return false;

    // Commit atomically only after all resources succeeded
    s->device = dev;
    s->context = ctx;
    s->dupl = dupl;
    s->full_tex = fullTex;
    s->mon_left = chosenDesc.DesktopCoordinates.left;
    s->mon_top = chosenDesc.DesktopCoordinates.top;
    s->mon_width = (int)texW;
    s->mon_height = (int)texH;
    s->tex_format = texFmt;
    s->staging.Reset();
    s->staging_w = 0;
    s->staging_h = 0;
    s->has_frame = false;
    return true;
}

bool ensure_full_tex_matches_unlocked(DxgiSession* s, ID3D11Texture2D* frameTex) {
    D3D11_TEXTURE2D_DESC fd{};
    frameTex->GetDesc(&fd);
    if (s->full_tex && (UINT)s->mon_width == fd.Width && (UINT)s->mon_height == fd.Height && s->tex_format == fd.Format) {
        return true;
    }
    D3D11_TEXTURE2D_DESC td{};
    td.Width = fd.Width;
    td.Height = fd.Height;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = fd.Format;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_DEFAULT;
    ComPtr<ID3D11Texture2D> nextTex;
    if (FAILED(s->device->CreateTexture2D(&td, nullptr, &nextTex))) return false;
    s->full_tex = nextTex;
    s->mon_width = (int)fd.Width;
    s->mon_height = (int)fd.Height;
    s->tex_format = fd.Format;
    s->staging.Reset();
    s->staging_w = 0;
    s->staging_h = 0;
    return true;
}

// High-water-mark staging texture: grows as needed, never thrashes when tiles of different sizes share 1 session
bool ensure_staging_unlocked(DxgiSession* s, int w, int h) {
    if (s->staging && s->staging_w >= w && s->staging_h >= h) return true;
    int nw = std::max(w, s->staging_w);
    int nh = std::max(h, s->staging_h);
    s->staging.Reset();
    s->staging_w = 0;
    s->staging_h = 0;

    D3D11_TEXTURE2D_DESC td{};
    td.Width = (UINT)nw;
    td.Height = (UINT)nh;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = s->tex_format;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_STAGING;
    td.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    if (FAILED(s->device->CreateTexture2D(&td, nullptr, &s->staging))) return false;
    s->staging_w = nw;
    s->staging_h = nh;
    return true;
}

int poll_one_frame_unlocked(DxgiSession* s, int timeout_ms) {
    if (!s->dupl || !s->full_tex || !s->context || !s->device) {
        if (!init_duplication_unlocked(s)) return APDX_ERR_LOST;
    }

    auto acquire_once = [&](UINT wait_ms, bool& got_pixels) -> HRESULT {
        got_pixels = false;
        ComPtr<IDXGIResource> res;
        DXGI_OUTDUPL_FRAME_INFO info{};
        HRESULT hr = s->dupl->AcquireNextFrame(wait_ms, &info, &res);
        if (FAILED(hr)) return hr;

        // Always release frameTex & res BEFORE ReleaseFrame() per Microsoft DXGI contract
        {
            if (res && (info.LastPresentTime.QuadPart != 0 || info.AccumulatedFrames > 0)) {
                ComPtr<ID3D11Texture2D> frameTex;
                if (SUCCEEDED(res.As(&frameTex)) && frameTex && ensure_full_tex_matches_unlocked(s, frameTex.Get())) {
                    s->context->CopyResource(s->full_tex.Get(), frameTex.Get());
                    s->has_frame = true;
                    got_pixels = true;
                }
            }
            res.Reset();
        }
        HRESULT hrRel = s->dupl->ReleaseFrame();
        if (FAILED(hrRel) && is_device_lost_hr(hrRel)) return hrRel;
        return S_OK;
    };

    bool got_new = false;
    HRESULT hr = acquire_once((UINT)std::max(0, timeout_ms), got_new);
    if (hr == S_OK) {
        // Drain up to 2 queued frames with timeout=0 so consumers always see the freshest desktop image
        for (int drain = 0; drain < 2; ++drain) {
            bool more = false;
            HRESULT hr2 = acquire_once(0, more);
            if (hr2 == S_OK) {
                if (more) got_new = true;
            } else if (hr2 == DXGI_ERROR_WAIT_TIMEOUT) {
                break;
            } else if (is_device_lost_hr(hr2)) {
                reset_session_unlocked(s);
                return APDX_ERR_LOST;
            } else {
                break;
            }
        }
        if (got_new) {
            s->frame_seq += 1;
            return APDX_OK;
        }
        // Cursor-only / metadata-only update (LastPresentTime == 0): do NOT emit bogus/black frame
        return APDX_NO_CHANGE;
    }

    if (hr == DXGI_ERROR_WAIT_TIMEOUT) {
        return APDX_NO_CHANGE;
    }
    if (is_device_lost_hr(hr)) {
        reset_session_unlocked(s);
        return APDX_ERR_LOST;
    }
    return APDX_ERR_FAILED;
}

int encode_bgra_to_jpeg(
    const uint8_t* bgra,
    int width,
    int height,
    size_t stride,
    int max_width,
    int quality,
    uint8_t* out_buf,
    int out_cap,
    int* out_size
) {
    if (!bgra || width <= 0 || height <= 0 || out_cap <= 0) return APDX_ERR_INVALID;
    if (stride < (size_t)width * 4) return APDX_ERR_INVALID;
    size_t buf_bytes = stride * (size_t)height;
    if (buf_bytes > (size_t)UINT_MAX) return APDX_ERR_INVALID;

    IWICImagingFactory* wic = get_thread_wic();
    if (!wic) return APDX_ERR_FAILED;

    int dst_w = width;
    int dst_h = height;
    bool need_scale = (max_width > 0 && width > max_width);
    if (need_scale) {
        dst_w = max_width;
        dst_h = std::max(1, (int)((int64_t)height * max_width / width));
    }

    BufferWriteStream memStream(out_buf, (size_t)out_cap);

    ComPtr<IWICBitmapEncoder> encoder;
    HRESULT hr = wic->CreateEncoder(GUID_ContainerFormatJpeg, nullptr, &encoder);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    hr = encoder->Initialize(&memStream, WICBitmapEncoderNoCache);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    ComPtr<IWICBitmapFrameEncode> frame;
    ComPtr<IPropertyBag2> props;
    hr = encoder->CreateNewFrame(&frame, &props);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    if (props) {
        PROPBAG2 opt{};
        opt.pstrName = const_cast<LPOLESTR>(L"ImageQuality");
        VARIANT var;
        VariantInit(&var);
        var.vt = VT_R4;
        var.fltVal = std::max(0.1f, std::min(1.0f, quality / 100.0f));
        props->Write(1, &opt, &var);
    }

    hr = frame->Initialize(props.Get());
    if (FAILED(hr)) return APDX_ERR_FAILED;
    hr = frame->SetSize((UINT)dst_w, (UINT)dst_h);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    if (!need_scale) {
        // Zero-copy fast path: write directly from mapped staging texture without 8.3 MB CreateBitmapFromMemory copy!
        WICPixelFormatGUID fmt = GUID_WICPixelFormat32bppBGR;
        hr = frame->SetPixelFormat(&fmt);
        if (FAILED(hr)) return APDX_ERR_FAILED;
        if (fmt == GUID_WICPixelFormat32bppBGR) {
            hr = frame->WritePixels((UINT)height, (UINT)stride, (UINT)buf_bytes, const_cast<BYTE*>(bgra));
        } else {
            ComPtr<IWICBitmap> bmp;
            hr = wic->CreateBitmapFromMemory(
                (UINT)width, (UINT)height, GUID_WICPixelFormat32bppBGR,
                (UINT)stride, (UINT)buf_bytes, const_cast<BYTE*>(bgra), &bmp
            );
            if (SUCCEEDED(hr)) hr = frame->WriteSource(bmp.Get(), nullptr);
        }
    } else {
        WICPixelFormatGUID fmt = GUID_WICPixelFormat24bppBGR;
        hr = frame->SetPixelFormat(&fmt);
        if (FAILED(hr)) return APDX_ERR_FAILED;

        ComPtr<IWICBitmap> bmp;
        hr = wic->CreateBitmapFromMemory(
            (UINT)width, (UINT)height, GUID_WICPixelFormat32bppBGR,
            (UINT)stride, (UINT)buf_bytes, const_cast<BYTE*>(bgra), &bmp
        );
        if (FAILED(hr)) return APDX_ERR_FAILED;

        ComPtr<IWICBitmapScaler> scaler;
        hr = wic->CreateBitmapScaler(&scaler);
        if (FAILED(hr)) return APDX_ERR_FAILED;
        hr = scaler->Initialize(bmp.Get(), (UINT)dst_w, (UINT)dst_h, WICBitmapInterpolationModeLinear);
        if (FAILED(hr)) return APDX_ERR_FAILED;
        hr = frame->WriteSource(scaler.Get(), nullptr);
    }

    if (FAILED(hr)) return APDX_ERR_FAILED;
    hr = frame->Commit();
    if (FAILED(hr)) return APDX_ERR_FAILED;
    hr = encoder->Commit();
    if (FAILED(hr)) return APDX_ERR_FAILED;

    if (memStream.size() == 0 || memStream.size() > (size_t)INT_MAX) return APDX_ERR_FAILED;
    *out_size = (int)memStream.size();
    if (memStream.overflowed()) return APDX_ERR_BUF_SMALL;
    return APDX_OK;
}

int encode_tile_unlocked(
    DxgiSession* s,
    int abs_or_rel_x,
    int abs_or_rel_y,
    bool coords_are_absolute,
    int w,
    int h,
    int max_width,
    int quality,
    uint8_t* out_buf,
    int out_cap,
    int* out_size
) {
    if (!s->has_frame || !s->full_tex || !s->context || !s->device) return APDX_NO_CHANGE;
    if (s->mon_width <= 0 || s->mon_height <= 0 || w <= 0 || h <= 0 || out_cap <= 0) return APDX_ERR_INVALID;
    if (s->tex_format != DXGI_FORMAT_B8G8R8A8_UNORM && s->tex_format != DXGI_FORMAT_B8G8R8X8_UNORM) {
        // Non-8-bit BGRA surface (e.g. HDR 10-bit/16-bit): let caller fall back cleanly rather than emitting corrupted pixels
        return APDX_ERR_FAILED;
    }

    int rel_x = coords_are_absolute ? (abs_or_rel_x - s->mon_left) : abs_or_rel_x;
    int rel_y = coords_are_absolute ? (abs_or_rel_y - s->mon_top) : abs_or_rel_y;
    if (w == s->mon_width && h == s->mon_height) {
        rel_x = 0;
        rel_y = 0;
    }

    int cx = std::max(0, std::min(rel_x, s->mon_width - 1));
    int cy = std::max(0, std::min(rel_y, s->mon_height - 1));
    int cw = std::max(1, std::min(w, s->mon_width - cx));
    int ch = std::max(1, std::min(h, s->mon_height - cy));

    if (!ensure_staging_unlocked(s, cw, ch)) return APDX_ERR_FAILED;

    D3D11_BOX box{};
    box.left = (UINT)cx;
    box.top = (UINT)cy;
    box.front = 0;
    box.right = (UINT)(cx + cw);
    box.bottom = (UINT)(cy + ch);
    box.back = 1;
    s->context->CopySubresourceRegion(s->staging.Get(), 0, 0, 0, 0, s->full_tex.Get(), 0, &box);

    D3D11_MAPPED_SUBRESOURCE mapped{};
    HRESULT hr = s->context->Map(s->staging.Get(), 0, D3D11_MAP_READ, 0, &mapped);
    if (FAILED(hr)) {
        if (is_device_lost_hr(hr) || (s->device && FAILED(s->device->GetDeviceRemovedReason()))) {
            reset_session_unlocked(s);
            return APDX_ERR_LOST;
        }
        return APDX_ERR_FAILED;
    }

    int rc = encode_bgra_to_jpeg(
        static_cast<const uint8_t*>(mapped.pData),
        cw,
        ch,
        (size_t)mapped.RowPitch,
        max_width,
        quality,
        out_buf,
        out_cap,
        out_size
    );
    s->context->Unmap(s->staging.Get(), 0);
    return rc;
}

} // namespace

extern "C" {

__declspec(dllexport) void* __stdcall dxgi_create(const wchar_t* device_name, int* out_rect4) {
    try {
        if (!device_name || !device_name[0]) return nullptr;
        auto* s = new (std::nothrow) DxgiSession();
        if (!s) return nullptr;
        wcsncpy_s(s->device_name, device_name, _TRUNCATE);
        if (!init_duplication_unlocked(s)) {
            delete s;
            return nullptr;
        }
        if (out_rect4) {
            out_rect4[0] = s->mon_left;
            out_rect4[1] = s->mon_top;
            out_rect4[2] = s->mon_width;
            out_rect4[3] = s->mon_height;
        }
        return s;
    } catch (...) {
        return nullptr;
    }
}

__declspec(dllexport) void __stdcall dxgi_destroy(void* handle) {
    try {
        auto* s = static_cast<DxgiSession*>(handle);
        if (!s) return;
        {
            std::lock_guard<std::mutex> g(s->mtx);
            reset_session_unlocked(s);
        }
        delete s;
    } catch (...) {
    }
}

__declspec(dllexport) int __stdcall dxgi_get_rect(void* handle, int* out_rect4) {
    try {
        auto* s = static_cast<DxgiSession*>(handle);
        if (!s || !out_rect4) return APDX_ERR_INVALID;
        std::lock_guard<std::mutex> g(s->mtx);
        out_rect4[0] = s->mon_left;
        out_rect4[1] = s->mon_top;
        out_rect4[2] = s->mon_width;
        out_rect4[3] = s->mon_height;
        return APDX_OK;
    } catch (...) {
        return APDX_ERR_FAILED;
    }
}

// Producer API: poll DXGI for a new desktop pixel frame (blocking up to timeout_ms).
// Writes monotonic frame sequence number to *out_seq.
__declspec(dllexport) int __stdcall dxgi_poll_frame(void* handle, int timeout_ms, uint64_t* out_seq) {
    try {
        auto* s = static_cast<DxgiSession*>(handle);
        if (!s) return APDX_ERR_INVALID;
        std::lock_guard<std::mutex> g(s->mtx);
        int rc = poll_one_frame_unlocked(s, timeout_ms);
        if (out_seq) *out_seq = s->frame_seq;
        return rc;
    } catch (...) {
        return APDX_ERR_FAILED;
    }
}

// Consumer API: GPU-crop & WIC-JPEG encode a tile using absolute desktop coordinates [abs_x, abs_y, w, h]
// from the latest cached GPU texture (zero AcquireNextFrame contention across multi-tile 4K Pods!).
__declspec(dllexport) int __stdcall dxgi_encode_tile_abs_jpeg(
    void* handle,
    int abs_x,
    int abs_y,
    int w,
    int h,
    int max_width,
    int quality,
    uint8_t* out_buf,
    int out_cap,
    int* out_size
) {
    try {
        auto* s = static_cast<DxgiSession*>(handle);
        if (!s || !out_buf || !out_size || w <= 0 || h <= 0 || out_cap <= 0) return APDX_ERR_INVALID;
        *out_size = 0;
        std::lock_guard<std::mutex> g(s->mtx);
        return encode_tile_unlocked(s, abs_x, abs_y, true, w, h, max_width, quality, out_buf, out_cap, out_size);
    } catch (...) {
        return APDX_ERR_FAILED;
    }
}

// Legacy combined API kept for direct standalone scripts/benchmarks
__declspec(dllexport) int __stdcall dxgi_capture_tile_jpeg(
    void* handle,
    int rel_x,
    int rel_y,
    int w,
    int h,
    int max_width,
    int quality,
    int timeout_ms,
    int force_encode,
    uint8_t* out_buf,
    int out_cap,
    int* out_size
) {
    try {
        auto* s = static_cast<DxgiSession*>(handle);
        if (!s || !out_buf || !out_size || w <= 0 || h <= 0 || out_cap <= 0) return APDX_ERR_INVALID;
        *out_size = 0;
        std::lock_guard<std::mutex> g(s->mtx);
        int prc = poll_one_frame_unlocked(s, timeout_ms);
        if (prc == APDX_ERR_LOST || prc == APDX_ERR_FAILED) return prc;
        if (prc == APDX_NO_CHANGE && (!force_encode || !s->has_frame)) return APDX_NO_CHANGE;
        return encode_tile_unlocked(s, rel_x, rel_y, false, w, h, max_width, quality, out_buf, out_cap, out_size);
    } catch (...) {
        return APDX_ERR_FAILED;
    }
}

} // extern "C"

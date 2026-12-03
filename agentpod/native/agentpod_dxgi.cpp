// AgentPod Native DXGI Desktop Duplication + GPU Tile Crop + WIC JPEG Encoder
// Zero third-party dependencies: links only d3d11.lib, dxgi.lib, windowscodecs.lib, ole32.lib, user32.lib.
// Supports multiple physical & virtual monitors (e.g., usbmmidd_v2 \\.\DISPLAY7, \\.\DISPLAY8)
// and GPU-side CopySubresourceRegion cropping for multi-tile 4K virtual displays.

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
#include <stdio.h>
#include <vector>
#include <algorithm>

using Microsoft::WRL::ComPtr;

// Return codes for dxgi_acquire_tile_jpeg
#define APDX_OK             1   // New frame captured and encoded
#define APDX_NO_CHANGE      0   // Timeout: no new desktop frame (0% CPU idle)
#define APDX_ERR_LOST      -1   // DXGI_ERROR_ACCESS_LOST (caller or internal should reinit)
#define APDX_ERR_INVALID   -2   // Invalid handle/args
#define APDX_ERR_FAILED    -3   // Generic DXGI/WIC error
#define APDX_ERR_BUF_SMALL -4   // Output buffer too small

struct DxgiSession {
    wchar_t device_name[64];
    int mon_left;
    int mon_top;
    int mon_width;
    int mon_height;

    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<IDXGIOutputDuplication> dupl;
    ComPtr<ID3D11Texture2D> full_tex;    // Cached latest full-output GPU texture (DEFAULT)
    ComPtr<ID3D11Texture2D> staging;     // Reusable CPU-read staging texture for requested tile
    int staging_w;
    int staging_h;
    bool has_frame;

    ComPtr<IWICImagingFactory> wic;
};

static void ensure_input_desktop() {
    HDESK hDesk = OpenInputDesktop(0, FALSE, MAXIMUM_ALLOWED);
    if (hDesk) {
        SetThreadDesktop(hDesk);
        CloseDesktop(hDesk);
    }
}

static bool init_duplication(DxgiSession* s) {
    ensure_input_desktop();
    s->dupl.Reset();
    s->full_tex.Reset();
    s->staging.Reset();
    s->context.Reset();
    s->device.Reset();
    s->staging_w = 0;
    s->staging_h = 0;
    s->has_frame = false;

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

    D3D_FEATURE_LEVEL levels[] = { D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0 };
    D3D_FEATURE_LEVEL chosenLevel = D3D_FEATURE_LEVEL_11_0;
    HRESULT hr = D3D11CreateDevice(
        chosenAdapter.Get(),
        D3D_DRIVER_TYPE_UNKNOWN,
        nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT,
        levels,
        ARRAYSIZE(levels),
        D3D11_SDK_VERSION,
        &s->device,
        &chosenLevel,
        &s->context
    );
    if (FAILED(hr)) return false;

    ComPtr<IDXGIOutput1> output1;
    hr = chosenOutput.As(&output1);
    if (FAILED(hr)) return false;

    hr = output1->DuplicateOutput(s->device.Get(), &s->dupl);
    if (FAILED(hr)) return false;

    s->mon_left = chosenDesc.DesktopCoordinates.left;
    s->mon_top = chosenDesc.DesktopCoordinates.top;
    s->mon_width = chosenDesc.DesktopCoordinates.right - chosenDesc.DesktopCoordinates.left;
    s->mon_height = chosenDesc.DesktopCoordinates.bottom - chosenDesc.DesktopCoordinates.top;

    D3D11_TEXTURE2D_DESC td{};
    td.Width = (UINT)s->mon_width;
    td.Height = (UINT)s->mon_height;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_DEFAULT;
    td.BindFlags = 0;
    hr = s->device->CreateTexture2D(&td, nullptr, &s->full_tex);
    if (FAILED(hr)) return false;

    if (!s->wic) {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&s->wic));
    }
    return s->wic != nullptr;
}

static bool ensure_staging(DxgiSession* s, int w, int h) {
    if (s->staging && s->staging_w == w && s->staging_h == h) return true;
    s->staging.Reset();
    D3D11_TEXTURE2D_DESC td{};
    td.Width = (UINT)w;
    td.Height = (UINT)h;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_STAGING;
    td.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    if (FAILED(s->device->CreateTexture2D(&td, nullptr, &s->staging))) return false;
    s->staging_w = w;
    s->staging_h = h;
    return true;
}

static int encode_bgra_to_jpeg(
    IWICImagingFactory* wic,
    const uint8_t* bgra,
    int width,
    int height,
    int stride,
    int max_width,
    int quality,
    uint8_t* out_buf,
    int out_cap,
    int* out_size
) {
    ComPtr<IWICBitmap> bmp;
    HRESULT hr = wic->CreateBitmapFromMemory(
        (UINT)width,
        (UINT)height,
        GUID_WICPixelFormat32bppBGR,
        (UINT)stride,
        (UINT)(stride * height),
        const_cast<BYTE*>(bgra),
        &bmp
    );
    if (FAILED(hr)) return APDX_ERR_FAILED;

    ComPtr<IWICBitmapSource> source = bmp;
    int dst_w = width;
    int dst_h = height;
    if (max_width > 0 && width > max_width) {
        dst_w = max_width;
        dst_h = std::max(1, (int)((int64_t)height * max_width / width));
        ComPtr<IWICBitmapScaler> scaler;
        hr = wic->CreateBitmapScaler(&scaler);
        if (FAILED(hr)) return APDX_ERR_FAILED;
        hr = scaler->Initialize(source.Get(), (UINT)dst_w, (UINT)dst_h, WICBitmapInterpolationModeLinear);
        if (FAILED(hr)) return APDX_ERR_FAILED;
        source = scaler;
    }

    ComPtr<IStream> memStream;
    hr = CreateStreamOnHGlobal(nullptr, TRUE, &memStream);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    ComPtr<IWICBitmapEncoder> encoder;
    hr = wic->CreateEncoder(GUID_ContainerFormatJpeg, nullptr, &encoder);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    hr = encoder->Initialize(memStream.Get(), WICBitmapEncoderNoCache);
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

    WICPixelFormatGUID fmt = GUID_WICPixelFormat24bppBGR;
    hr = frame->SetPixelFormat(&fmt);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    hr = frame->WriteSource(source.Get(), nullptr);
    if (FAILED(hr)) return APDX_ERR_FAILED;
    hr = frame->Commit();
    if (FAILED(hr)) return APDX_ERR_FAILED;
    hr = encoder->Commit();
    if (FAILED(hr)) return APDX_ERR_FAILED;

    STATSTG st{};
    hr = memStream->Stat(&st, STATFLAG_NONAME);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    int total = (int)st.cbSize.QuadPart;
    if (total > out_cap) {
        *out_size = total;
        return APDX_ERR_BUF_SMALL;
    }

    HGLOBAL hMem = nullptr;
    hr = GetHGlobalFromStream(memStream.Get(), &hMem);
    if (FAILED(hr) || !hMem) return APDX_ERR_FAILED;

    void* ptr = GlobalLock(hMem);
    if (!ptr) return APDX_ERR_FAILED;
    memcpy(out_buf, ptr, (size_t)total);
    GlobalUnlock(hMem);
    *out_size = total;
    return APDX_OK;
}

extern "C" {

__declspec(dllexport) void* __stdcall dxgi_create(const wchar_t* device_name, int* out_rect4) {
    if (!device_name || !device_name[0]) return nullptr;
    auto* s = new DxgiSession();
    wcsncpy_s(s->device_name, device_name, _TRUNCATE);
    if (!init_duplication(s)) {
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
}

__declspec(dllexport) void __stdcall dxgi_destroy(void* handle) {
    auto* s = static_cast<DxgiSession*>(handle);
    if (!s) return;
    delete s;
}

// Acquire next DXGI frame (if available within timeout_ms) and GPU-crop + WIC-JPEG encode [rel_x, rel_y, w, h].
// If force_encode != 0 and no new frame arrived within timeout_ms, encodes from cached GPU texture (if available).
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
    auto* s = static_cast<DxgiSession*>(handle);
    if (!s || !out_buf || !out_size || w <= 0 || h <= 0) return APDX_ERR_INVALID;
    *out_size = 0;

    if (!s->dupl) {
        if (!init_duplication(s)) return APDX_ERR_LOST;
    }

    // Clamp tile rect inside monitor bounds
    int cx = std::max(0, std::min(rel_x, s->mon_width - 1));
    int cy = std::max(0, std::min(rel_y, s->mon_height - 1));
    int cw = std::max(1, std::min(w, s->mon_width - cx));
    int ch = std::max(1, std::min(h, s->mon_height - cy));

    ComPtr<IDXGIResource> res;
    DXGI_OUTDUPL_FRAME_INFO info{};
    HRESULT hr = s->dupl->AcquireNextFrame((UINT)std::max(0, timeout_ms), &info, &res);

    bool got_new = false;
    if (hr == S_OK && res) {
        ComPtr<ID3D11Texture2D> frameTex;
        if (SUCCEEDED(res.As(&frameTex))) {
            // Copy GPU desktop surface into our persistent GPU texture (pure GPU VRAM->VRAM, <0.2ms)
            s->context->CopyResource(s->full_tex.Get(), frameTex.Get());
            s->has_frame = true;
            got_new = true;
        }
        s->dupl->ReleaseFrame();
        // Also drain any immediately queued newer frame (timeout=0) so we always show the freshest frame
        for (int drain = 0; drain < 2; ++drain) {
            ComPtr<IDXGIResource> res2;
            DXGI_OUTDUPL_FRAME_INFO info2{};
            HRESULT hr2 = s->dupl->AcquireNextFrame(0, &info2, &res2);
            if (hr2 == S_OK && res2) {
                ComPtr<ID3D11Texture2D> frameTex2;
                if (SUCCEEDED(res2.As(&frameTex2))) {
                    s->context->CopyResource(s->full_tex.Get(), frameTex2.Get());
                }
                s->dupl->ReleaseFrame();
            } else {
                break;
            }
        }
    } else if (hr == DXGI_ERROR_WAIT_TIMEOUT) {
        if (!force_encode || !s->has_frame) {
            return APDX_NO_CHANGE;
        }
    } else if (hr == DXGI_ERROR_ACCESS_LOST || hr == DXGI_ERROR_INVALID_CALL) {
        // Attempt immediate self-recovery once
        if (!init_duplication(s)) return APDX_ERR_LOST;
        return APDX_NO_CHANGE;
    } else {
        return APDX_ERR_FAILED;
    }

    if (!s->has_frame) return APDX_NO_CHANGE;
    if (!got_new && !force_encode) return APDX_NO_CHANGE;

    if (!ensure_staging(s, cw, ch)) return APDX_ERR_FAILED;

    // GPU-side sub-rect crop straight into staging texture
    D3D11_BOX box{};
    box.left = (UINT)cx;
    box.top = (UINT)cy;
    box.front = 0;
    box.right = (UINT)(cx + cw);
    box.bottom = (UINT)(cy + ch);
    box.back = 1;
    s->context->CopySubresourceRegion(s->staging.Get(), 0, 0, 0, 0, s->full_tex.Get(), 0, &box);

    D3D11_MAPPED_SUBRESOURCE mapped{};
    hr = s->context->Map(s->staging.Get(), 0, D3D11_MAP_READ, 0, &mapped);
    if (FAILED(hr)) return APDX_ERR_FAILED;

    int rc = encode_bgra_to_jpeg(
        s->wic.Get(),
        static_cast<const uint8_t*>(mapped.pData),
        cw,
        ch,
        (int)mapped.RowPitch,
        max_width,
        quality,
        out_buf,
        out_cap,
        out_size
    );
    s->context->Unmap(s->staging.Get(), 0);
    return rc;
}

} // extern "C"

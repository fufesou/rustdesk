#define UNICODE
#include <windows.h>
#include <ole2.h>
#include <shlobj.h>
#include <cstdio>
#include <cstdlib>

static void report_desktop(const wchar_t* stage) {
    WCHAR upper[120] = {}, original[120] = {}, front[120] = {};
    GetClassNameW(WindowFromPoint({353, 289}), upper, ARRAYSIZE(upper));
    GetClassNameW(WindowFromPoint({353, 435}), original, ARRAYSIZE(original));
    GetClassNameW(GetForegroundWindow(), front, ARRAYSIZE(front));
    wprintf(L"Desktop %ls upper=%ls original=%ls foreground=%ls\n", stage, upper, original, front);
}

class Source final : public IDropSource {
 public:
    Source(POINT destination, HWND viewer) : destination_(destination), viewer_(viewer) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid != IID_IUnknown && iid != IID_IDropSource) return E_NOINTERFACE;
        *out = this;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++refs; }
    ULONG STDMETHODCALLTYPE Release() override { return --refs; }
    HRESULT STDMETHODCALLTYPE QueryContinueDrag(BOOL esc, DWORD) override {
        if (esc) return DRAGDROP_S_CANCEL;
        if (!release) return S_OK;
        HWND hit = WindowFromPoint(destination_);
        WCHAR name[120] = {};
        GetClassNameW(hit, name, ARRAYSIZE(name));
        bool viewer = GetAncestor(hit, GA_ROOT) == viewer_;
        wprintf(L"Controller drop at %ld, %ld over %ls, expected viewer %d\n",
                destination_.x, destination_.y, name, viewer);
        if (!viewer || wcscmp(name, L"FLUTTERVIEW")) return DRAGDROP_S_CANCEL;
        // The capture ends when this callback returns. Move back to the source
        // before the shared desktop starts feeding viewer hover events to itself.
        if (!SetCursorPos(10, 10)) return E_FAIL;
        // Let the controller process the source's exit before Drop. Both
        // processes share the same pointer only in the loopback fixture.
        const auto until = GetTickCount64() + 500;
        POINT observed{};
        while (GetTickCount64() < until) {
            if (!GetCursorPos(&observed)) return E_FAIL;
            if (observed.x != 10 || observed.y != 10) break;
            Sleep(5);
        }
        wprintf(L"Last pre-drop pointer %ld, %ld\n", observed.x, observed.y);
        report_desktop(L"before-drop");
        return DRAGDROP_S_DROP;
    }
    HRESULT STDMETHODCALLTYPE GiveFeedback(DWORD effect) override {
        if (!entered) {
            entered = true;
            // Start over the source. Only move onto the viewer once OLE
            // owns capture, so it receives DragEnter rather than mouse hover.
            if (!SetCursorPos(destination_.x, destination_.y)) return E_FAIL;
            return DRAGDROP_S_USEDEFAULTCURSORS;
        }
        // OLE can call GiveFeedback again after QueryContinueDrag moved back.
        if (!release) {
            HWND capture = GetCapture();
            POINT pt{};
            if (!capture || !GetCursorPos(&pt)) return E_FAIL;
            if (pt.x != destination_.x || pt.y != destination_.y) return DRAGDROP_S_USEDEFAULTCURSORS;
            wprintf(L"Feedback at destination %lu\n", effect);
            if (!ScreenToClient(capture, &pt)) return E_FAIL;
            release = true;
            if (!PostMessageW(capture, WM_LBUTTONUP, 0, MAKELPARAM(pt.x,pt.y))) return E_FAIL;
        }
        return DRAGDROP_S_USEDEFAULTCURSORS;
    }
 private:
    POINT destination_;
    HWND viewer_;
    bool entered = false;
    bool release = false;
    ULONG refs = 1;
};

static HRESULT file_object(const wchar_t* path, IDataObject** data) {
    PIDLIST_ABSOLUTE pidl = nullptr;
    HRESULT hr = SHParseDisplayName(path, nullptr, &pidl, 0, nullptr);
    if (FAILED(hr)) return hr;
    IShellFolder* parent = nullptr;
    PCUITEMID_CHILD leaf = nullptr;
    hr = SHBindToParent(pidl, IID_PPV_ARGS(&parent), &leaf);
    if (SUCCEEDED(hr)) {
        hr = parent->GetUIObjectOf(nullptr, 1, &leaf, IID_IDataObject, nullptr,
                                   reinterpret_cast<void**>(data));
        parent->Release();
    }
    CoTaskMemFree(pidl);
    return hr;
}

static HWND capture_source() {
    auto window = CreateWindowExW(0, L"STATIC", L"Drop source", WS_POPUP | WS_VISIBLE,
                                  0, 0, 24, 24, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    if (window) {
        SetForegroundWindow(window);
        SetCapture(window);
    }
    return window;
}

int wmain(int argc, wchar_t** argv) {
    if (argc != 6 || !GetEnvironmentVariableW(L"GITHUB_ACTIONS", nullptr, 0)) return 2;
    SetProcessDPIAware();
    if (FAILED(OleInitialize(nullptr))) return 3;
    IDataObject* object = nullptr;
    HRESULT hr = file_object(argv[1], &object);
    if (FAILED(hr)) return 4;
    POINT pt{_wtol(argv[2]), _wtol(argv[3])};
    HWND viewer = reinterpret_cast<HWND>(_wcstoui64(argv[5], nullptr, 10));
    // Capture the pointer as an actual drag source does. The viewer and the
    // controlled desktop share a pointer on this single-machine fixture.
    HWND origin = capture_source();
    report_desktop(L"before-drag");
    if (!origin || GetCapture() != origin) return 7;
    if (!SetCursorPos(10, 10) || !PostThreadMessageW(GetCurrentThreadId(),
            WM_MOUSEMOVE, MK_LBUTTON, MAKELPARAM(10,10))) return 5;
    Source source(pt, viewer);
    DWORD effect = 0;
    hr = DoDragDrop(object, &source, DROPEFFECT_COPY, &effect);
    report_desktop(L"after-drop");
    DestroyWindow(origin);
    object->Release();
    OleUninitialize();
    wprintf(L"Controller OLE status %#lx, effect %lu\n", hr, effect);
    if (hr != DRAGDROP_S_DROP) return 6;
    DWORD expected = !wcscmp(argv[4], L"reject") ? DROPEFFECT_NONE : DROPEFFECT_COPY;
    return effect == expected ? 0 : 8;
}
